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


class ApiLLMError(RuntimeError):
    """Safe error message: never include endpoint credentials or response bodies."""


@dataclass(frozen=True)
class ApiLLMConfig:
    base_url: str
    model: str
    api_key: str = field(default="", repr=False)
    timeout: float = 60.0
    include_usage: bool = True

    def __post_init__(self):
        url = urlsplit(self.base_url)
        if (url.scheme not in ("http", "https") or not url.hostname or
                url.username or url.password or url.query or url.fragment):
            raise ValueError("LLM base URL must be an HTTP(S) API root without credentials or query")
        if not self.model.strip() or not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("LLM model and positive finite timeout are required")

    @property
    def endpoint(self):
        return self.base_url.rstrip("/") + "/chat/completions"


def chat_messages(system, history, exchanges=()):
    messages = [{"role": "system", "content": system}]
    messages.extend({"role": m["role"], "content": m["content"]} for m in history
                    if m["role"] in ("user", "assistant"))
    for batch in exchanges:
        calls = [{"id": r["call_id"], "type": "function",
                  "function": {"name": r["name"], "arguments": r["arguments"]}}
                 for r in batch]
        messages.append({"role": "assistant", "content": None, "tool_calls": calls})
        messages.extend({"role": "tool", "tool_call_id": r["call_id"],
                         "content": r["output"]} for r in batch)
    return messages


@dataclass
class ApiLLMOutput:
    text: str = ""
    tool_calls: tuple = ()
    finish_reason: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


async def sse_data(lines):
    """Decode SSE event boundaries, including multi-line data and comments."""
    data = []
    async for line in lines:
        if not line:
            if data:
                yield "\n".join(data)
                data.clear()
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
    if data:
        yield "\n".join(data)


async def stream_chat(config, messages, *, tools=(), sampling=None, client=None):
    """Yield cumulative visible text, then exactly one validated terminal output.

    Cancellation closes the HTTP response; no implicit retries or local fallback.
    Provider reasoning fields are ignored. Tool arguments are buffered until
    terminal validation, never forwarded to speech.
    """
    payload = {"model": config.model, "messages": messages, "stream": True}
    if config.include_usage:
        payload["stream_options"] = {"include_usage": True}
    if tools:
        payload["tools"] = list(tools)
    for key in ("temperature", "top_p", "max_tokens", "presence_penalty",
                "frequency_penalty"):
        value = (sampling or {}).get(key)
        if value is not None:
            payload[key] = value
    headers = {"Accept": "text/event-stream"}
    if config.api_key:
        headers["Authorization"] = "Bearer " + config.api_key
    owned = client is None
    client = client or httpx.AsyncClient(timeout=config.timeout, follow_redirects=False)
    text, calls, finish, usage = "", {}, None, {}
    try:
        async with asyncio.timeout(config.timeout):
            async with client.stream("POST", config.endpoint, json=payload, headers=headers,
                                     timeout=config.timeout) as response:
                if response.status_code != 200:
                    raise ApiLLMError(f"Remote LLM HTTP {response.status_code}")
                async for data in sse_data(response.aiter_lines()):
                    if data == "[DONE]":
                        break
                    event = json.loads(data)
                    if event.get("error"):
                        raise ApiLLMError("Remote LLM returned an error")
                    if isinstance(event.get("usage"), dict):
                        usage = event["usage"]
                    for choice in event.get("choices") or []:
                        if choice.get("index", 0) != 0 or finish is not None:
                            raise ApiLLMError("Unexpected remote LLM choice")
                        delta = choice.get("delta") or {}
                        content = delta.get("content")
                        if content:
                            if not isinstance(content, str):
                                raise ApiLLMError("Unsupported remote LLM content")
                            text += content
                            yield ApiLLMOutput(text=text)
                        for part in delta.get("tool_calls") or []:
                            index = part["index"]
                            if type(index) is not int or not 0 <= index < 32:
                                raise ApiLLMError("Invalid remote tool index")
                            call = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                            call["id"] += part.get("id") or ""
                            function = part.get("function") or {}
                            call["name"] += function.get("name") or ""
                            call["arguments"] += function.get("arguments") or ""
                        finish = choice.get("finish_reason")
        if finish not in ("stop", "length", "tool_calls"):
            raise ApiLLMError("Remote LLM stream ended without a supported terminal reason")
        allowed = {t["function"]["name"] for t in tools}
        ids = set()
        if bool(calls) != (finish == "tool_calls"):
            raise ApiLLMError("Incomplete remote tool call stream")
        for call in calls.values():
            if (not call["id"] or call["id"] in ids or call["name"] not in allowed or
                    not isinstance(json.loads(call["arguments"]), dict)):
                raise ApiLLMError("Invalid or undeclared remote tool call")
            ids.add(call["id"])
        def count(key):
            value = usage.get(key)
            return value if type(value) is int and value >= 0 else None
        yield ApiLLMOutput(text, tuple(calls[i] for i in sorted(calls)), finish,
                           count("prompt_tokens"), count("completion_tokens"))
    except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
        raise ApiLLMError("Remote LLM transport or protocol failure") from None
    finally:
        if owned:
            await client.aclose()
