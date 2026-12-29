"""Streaming OpenAI-compatible LLM transport (no GPU or native engine ownership).

This module is deliberately independent of StageRuntime. The integration must
preserve the native request fence, output lifecycle and structured tool calls.
"""
import asyncio
import json
import math
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from omniduplex_native.provider_observation import attach_error_detail, read_http_error_detail
from omniduplex_native.api_providers import CLOUD_PROVIDERS, chat_payload, provider_url


class ApiLLMError(RuntimeError):
    """Safe error message: never include endpoint credentials or response bodies."""


class ApiLLMTimeout(ApiLLMError):
    """Bounded upstream deadline or HTTP timeout."""
    outcome = "timeout"


class ApiLLMRateLimited(ApiLLMError):
    """Explicit upstream HTTP 429; no automatic retry."""
    outcome = "rate_limited"


class ApiLLMNetworkError(ApiLLMError):
    outcome = "network_error"


class ApiLLMProtocolError(ApiLLMError):
    outcome = "protocol_error"


@dataclass
class StreamDiagnostics:
    phase: str = "connect"
    http_status: int | None = None
    first_sse: bool = False
    first_text: bool = False
    terminal: str | None = None

    def attach(self, error, source):
        # Internal logging only: no upstream exception message or payload.
        error.diagnostics = (
            self.phase, self.http_status, self.first_sse, self.first_text,
            self.terminal or "none", type(source).__name__,
        )
        return error


@dataclass(frozen=True)
class ApiLLMConfig:
    base_url: str = field(repr=False)
    model: str
    api_key: str = field(default="", repr=False)
    timeout: float = 60.0
    include_usage: bool = True
    provider: str = "openai"
    enable_thinking: bool | None = None
    thinking_parameters: tuple[tuple[str, object], ...] = field(default=(), repr=False)

    def __post_init__(self):
        root = provider_url(self.provider, self.base_url)
        object.__setattr__(self, "base_url", root)
        url = urlsplit(root)
        if (url.scheme not in ("http", "https") or not url.hostname or
                url.username or url.password or url.query or url.fragment):
            raise ValueError("LLM base URL must be an HTTP(S) API root without credentials or query")
        if self.provider in CLOUD_PROVIDERS and (url.scheme != "https" or not self.api_key.strip()):
            raise ValueError("Cloud API provider requires HTTPS and a server-owned API key")
        if self.provider == "minimax" and not url.path.rstrip("/").endswith("/anthropic"):
            raise ValueError("MiniMax requires an Anthropic API root")
        if self.enable_thinking is not None and type(self.enable_thinking) is not bool:
            raise ValueError("Invalid API LLM thinking override")
        if self.provider == "openai" and self.enable_thinking is not None:
            raise ValueError("Generic OpenAI route does not accept a thinking override")
        if not self.model.strip() or not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("LLM model and positive finite timeout are required")

    @property
    def endpoint(self):
        suffix = "/v1/messages" if self.provider == "minimax" else "/chat/completions"
        return self.base_url.rstrip("/") + suffix


def chat_messages(system, history, exchanges=()):
    exchanges = [batch for batch in exchanges if batch]
    messages = [{"role": "system", "content": system}]
    messages.extend({"role": m["role"], "content": m["content"]} for m in history
                    if m["role"] in ("user", "assistant"))
    if exchanges and "api_context" in exchanges[0][0]:
        # Playback may have committed the assistant prefix already. Replay the
        # provider's original assistant turn once, together with its calls.
        while messages[-1]["role"] == "assistant":
            messages.pop()
    for batch in exchanges:
        calls = []
        for result in batch:
            context = result.get("api_context", {})
            call = {"id": context.get("id", result["call_id"]), "type": "function",
                    "function": {"name": result["name"], "arguments": result["arguments"]}}
            if "extra_content" in context:
                call["extra_content"] = context["extra_content"]
            calls.append(call)
        assistant = {"role": "assistant", "content": "",
                     **batch[0].get("api_context", {}).get("assistant", {}), "tool_calls": calls}
        messages.append(assistant)
        messages.extend({"role": "tool", "tool_call_id": call["id"], "content": result["output"]}
                        for call, result in zip(calls, batch, strict=True))
    return messages


@dataclass
class ApiLLMOutput:
    text: str = ""
    tool_calls: tuple = ()
    finish_reason: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    reasoning_content: str | None = field(default=None, repr=False)
    provider_blocks: list | None = field(default=None, repr=False)
    # Terminal evidence only; never expose reasoning content as diagnostic data.
    reasoning_observed: bool | None = None
    api_reasoning_display: dict | None = field(default=None, repr=False)


MAX_STREAM_BYTES = 8 * 1024 * 1024
MAX_SSE_EVENT_BYTES = 1024 * 1024


async def bounded_sse_lines(response):
    """Bound decoded stream bytes before buffering a complete SSE line."""
    pending = bytearray()
    total = 0
    # No fixed chunk size: HTTPX must not accumulate small token deltas.
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > MAX_STREAM_BYTES:
            raise ApiLLMProtocolError("Remote LLM stream exceeds size limit")
        pending.extend(chunk)
        while (end := pending.find(b"\n")) >= 0:
            if end > MAX_SSE_EVENT_BYTES:
                raise ApiLLMProtocolError("Remote LLM SSE line exceeds size limit")
            line = bytes(pending[:end]).removesuffix(b"\r")
            del pending[:end + 1]
            yield line.decode("utf-8")
        if len(pending) > MAX_SSE_EVENT_BYTES:
            raise ApiLLMProtocolError("Remote LLM SSE line exceeds size limit")
    if pending:
        yield bytes(pending).removesuffix(b"\r").decode("utf-8")


async def sse_data(lines):
    """Decode SSE event boundaries, including multi-line data and comments."""
    data = []
    size = 0
    async for line in lines:
        if not line:
            if data:
                yield "\n".join(data)
                data.clear()
                size = 0
        elif line.startswith("data:"):
            fragment = line[5:].removeprefix(" ")
            size += len(fragment.encode("utf-8")) + 1
            if size > MAX_SSE_EVENT_BYTES:
                raise ApiLLMProtocolError("Remote LLM SSE event exceeds size limit")
            data.append(fragment)
    if data:
        yield "\n".join(data)


def provider_error(detail):
    return attach_error_detail(ApiLLMError("Remote LLM returned an error"), detail)


async def http_error(response):
    message = f"Remote LLM HTTP {response.status_code}"
    detail, diagnostic = await read_http_error_detail(response)
    if response.status_code == 429:
        failure = ApiLLMRateLimited(message)
    else:
        if response.status_code == 400:
            # Preserve existing safe worker-facing diagnostic field names.
            for field_name in ("reasoning_content", "thought_signature", "tool_call_id", "tool_calls"):
                if field_name.encode() in diagnostic.lower():
                    message += f" ({field_name})"
                    break
        failure = ApiLLMError(message)
    return attach_error_detail(failure, detail)


async def drain_terminal(events, timing=None):
    # A legal terminal marker may precede the HTTP body EOF. Reuse only if
    # HTTPX consumes that EOF; do not wait indefinitely or process another
    # generation. On timeout/malformed tail the context closes the socket.
    try:
        async with asyncio.timeout(.025):
            async for _ in events:
                break
    except (TimeoutError, ApiLLMError, httpx.HTTPError, UnicodeError):
        pass
    finally:
        if timing is not None:timing.mark("drain_end_ms")


async def stream_chat(config, messages, *, tools=(), sampling=None, client=None, timing=None):
    """Yield cumulative visible text, then exactly one validated terminal output.

    Cancellation closes the HTTP response; no implicit retries or local fallback.
    Tool context is kept on the terminal output for the provider continuation.
    """
    if config.provider == "minimax":
        from contextlib import aclosing
        from omniduplex_native.api_minimax import stream_minimax
        async with aclosing(stream_minimax(config, messages, tools=tools, sampling=sampling,
                                          client=client,timing=timing)) as stream:
            async for output in stream:
                yield output
        return
    try:
        payload = chat_payload(config, messages, tools, sampling)
    except ValueError:
        raise ApiLLMError("Unsupported API LLM provider configuration") from None
    headers = {"Accept": "text/event-stream"}
    if config.api_key:
        headers["Authorization"] = "Bearer " + config.api_key
    owned = client is None
    client = client or httpx.AsyncClient(timeout=config.timeout, follow_redirects=False, trust_env=False)
    text, calls, finish, usage = "", {}, None, {}
    reasoning = None
    from omniduplex_native.reasoning_display import DisplayStream
    display = DisplayStream(config)
    diag = StreamDiagnostics()
    try:
        async with asyncio.timeout(config.timeout):
            if timing is not None:timing.mark("http_start_ms")
            options={"extensions":{"trace":timing.trace}} if timing is not None else {}
            async with client.stream("POST", config.endpoint, json=payload, headers=headers,
                                     timeout=config.timeout,**options) as response:
                if timing is not None:timing.mark("http_headers_ms")
                diag.phase, diag.http_status = "http_status", response.status_code
                if response.status_code != 200:
                    raise await http_error(response)
                diag.phase = "sse_read"
                events=sse_data(bounded_sse_lines(response))
                async for data in events:
                    if data == "[DONE]":
                        if timing is not None:timing.mark("provider_terminal_ms")
                        if not owned:await drain_terminal(events,timing)
                        break
                    diag.phase = "sse_decode"
                    event = json.loads(data)
                    if isinstance(event, dict):
                        diag.first_sse = True
                        if timing is not None:timing.mark("first_sse_ms")
                    diag.phase = "sse_schema"
                    if event.get("error"):
                        raise provider_error(event["error"])
                    if isinstance(event.get("usage"), dict):
                        usage = event["usage"]
                    for choice in event.get("choices") or []:
                        if choice.get("index", 0) != 0:
                            raise ApiLLMProtocolError("Unexpected remote LLM choice")
                        delta = choice.get("delta") or {}
                        if finish is not None:
                            # DeepSeek may attach usage to a repeated terminal
                            # choice rather than a separate choices=[] chunk.
                            if (config.provider == "deepseek" and isinstance(event.get("usage"), dict)
                                    and not any(delta.values()) and choice.get("finish_reason") == finish):
                                continue
                            raise ApiLLMProtocolError("Unexpected remote LLM choice")
                        fragment = delta.get("reasoning_content")
                        if isinstance(fragment, str):
                            reasoning = (reasoning or "") + fragment
                            for public in display.append(fragment):
                                yield ApiLLMOutput(text=text, api_reasoning_display=public)
                        content = delta.get("content")
                        if content or delta.get("tool_calls"):
                            done = display.finish()
                            if done is not None:
                                yield ApiLLMOutput(text=text, api_reasoning_display=done)
                        if content:
                            if not isinstance(content, str):
                                raise ApiLLMProtocolError("Unsupported remote LLM content")
                            text += content
                            diag.first_text = True
                            if timing is not None and content.strip():timing.mark("first_text_ms")
                            yield ApiLLMOutput(text=text)
                        for part in delta.get("tool_calls") or []:
                            index = part["index"]
                            if type(index) is not int or not 0 <= index < 32:
                                raise ApiLLMProtocolError("Invalid remote tool index")
                            call = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                            call["id"] += part.get("id") or ""
                            function = part.get("function") or {}
                            call["name"] += function.get("name") or ""
                            call["arguments"] += function.get("arguments") or ""
                            extra = part.get("extra_content")
                            if isinstance(extra, dict):
                                call.setdefault("extra_content", {}).update(extra)
                        finish = choice.get("finish_reason")
                        if config.provider == "qwen" and finish == "null":
                            finish = None
                        if finish is not None:
                            diag.terminal = finish if finish in ("stop", "length", "tool_calls") else "unsupported"
                    diag.phase = "sse_read"
        if timing is not None and finish is not None:timing.mark("provider_terminal_ms")
        diag.phase = "terminal_validation"
        if finish not in ("stop", "length", "tool_calls"):
            raise ApiLLMProtocolError("Remote LLM stream ended without a supported terminal reason")
        allowed = {t["function"]["name"] for t in tools}
        ids = set()
        if bool(calls) != (finish == "tool_calls"):
            raise ApiLLMProtocolError("Incomplete remote tool call stream")
        for call in calls.values():
            if (not call["id"] or call["id"] in ids or call["name"] not in allowed or
                    not isinstance(json.loads(call["arguments"]), dict)):
                raise ApiLLMProtocolError("Invalid or undeclared remote tool call")
            ids.add(call["id"])
        def count(key):
            value = usage.get(key)
            return value if type(value) is int and value >= 0 else None
        done = display.finish()
        if done is not None:
            yield ApiLLMOutput(text=text, api_reasoning_display=done)
        yield ApiLLMOutput(text, tuple(calls[i] for i in sorted(calls)), finish,
                           count("prompt_tokens"), count("completion_tokens"), reasoning if calls else None,
                           reasoning_observed=bool(reasoning and reasoning.strip()))
    except ApiLLMError as exc:
        diag.attach(exc, exc)
        raise
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise diag.attach(ApiLLMTimeout("Remote LLM timeout"), exc) from None
    except (httpx.NetworkError, httpx.ProxyError) as exc:
        raise diag.attach(ApiLLMNetworkError("Remote LLM network failure"), exc) from None
    except (httpx.ProtocolError, httpx.DecodingError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise diag.attach(ApiLLMProtocolError("Remote LLM transport or protocol failure"), exc) from None
    except httpx.HTTPError as exc:
        raise diag.attach(ApiLLMError("Remote LLM transport or protocol failure"), exc) from None
    finally:
        if owned:
            await client.aclose()
