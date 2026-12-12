"""OpenAI-compatible SSE transport, independent of GPU runtime."""
import asyncio
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from urllib.parse import urlsplit

from omniduplex_native.prompt import complete_turns

PAYLOAD_KEY = "cascade_api_payload"
MAX_EVENT = 1_000_000
MAX_ARGS = 65536


class RemoteLLMError(RuntimeError):
    """Safe diagnostic; no provider body, URL, or credential."""


def enabled():
    return os.getenv("OMNI_LLM_BACKEND", "local") == "api"


@dataclass(frozen=True, repr=False)
class ApiConfig:
    base_url: str
    model: str
    api_key: str = ""
    timeout: float = 30.0
    include_usage: bool = True
    vllm_params: bool = False

    @classmethod
    def from_env(cls):
        base = os.getenv("OMNI_LLM_API_BASE_URL", "").strip().rstrip("/")
        model = os.getenv("OMNI_LLM_API_MODEL", "").strip()
        key = os.getenv("OMNI_LLM_API_KEY", "")
        try:
            p = urlsplit(base)
            valid = (p.scheme in {"http", "https"} and p.hostname and
                     not p.username and not p.password and not p.query and not p.fragment and
                     not any(c.isspace() for c in base))
            p.port
            timeout = float(os.getenv("OMNI_LLM_API_TIMEOUT_S", "30"))
        except (ValueError, TypeError):
            raise ValueError("Invalid remote LLM URL or timeout") from None
        if not valid or base.endswith("/chat/completions"):
            raise ValueError("Set OMNI_LLM_API_BASE_URL to the API base, e.g. http://router:8099/v1")
        if not model or len(model) > 256 or any(ord(c) < 32 for c in model):
            raise ValueError("Set OMNI_LLM_API_MODEL")
        if not math.isfinite(timeout) or not 0 < timeout <= 600:
            raise ValueError("OMNI_LLM_API_TIMEOUT_S must be in (0, 600]")
        if "\r" in key or "\n" in key:
            raise ValueError("Invalid remote LLM API key")
        flags = [os.getenv("OMNI_LLM_API_INCLUDE_USAGE", "1"),
                 os.getenv("OMNI_LLM_API_VLLM_PARAMS", "0")]
        if any(v not in {"0", "1"} for v in flags):
            raise ValueError("Remote LLM flags must be 0 or 1")
        return cls(base, model, key, timeout, flags[0] == "1", flags[1] == "1")


def api_prompt(tokenizer, info, history, tools, exchanges=(), *, budget):
    """Standard structured chat; local tokenizer estimates context only."""
    turns = complete_turns(history)
    if not turns:
        raise ValueError("No user turn to render")
    suffix = []
    for batch in exchanges:
        calls = [{"id": r["call_id"], "type": "function", "function": {
            "name": r["name"], "arguments": r["arguments"]}} for r in batch]
        suffix.append({"role": "assistant", "content": None, "tool_calls": calls})
        suffix.extend({"role": "tool", "tool_call_id": r["call_id"], "content": r["output"]} for r in batch)

    def render():
        messages = [{"role": "system", "content": info["instructions"]}]
        messages.extend(m for turn in turns for m in turn)
        messages.extend(suffix)
        encoded = json.dumps({"messages": messages, "tools": tools}, ensure_ascii=False, separators=(",", ":"))
        return encoded, len(tokenizer.encode(encoded, add_special_tokens=False))

    encoded, size = render()
    while size > budget and len(turns) > 1:
        turns.pop(0)
        encoded, size = render()
    observations = [m for m in suffix if m["role"] == "tool"]
    originals = [m["content"] for m in observations]
    cap = max((len(v) for v in originals), default=0)
    while size > budget and observations and cap > 0:
        cap //= 2
        for msg, original in zip(observations, originals):
            msg["content"] = original if len(original) <= cap else json.dumps(
                {"truncated": True, "original_chars": len(original), "preview": original[:cap]}, ensure_ascii=False)
        encoded, size = render()
    if size > budget:
        raise ValueError("Remote LLM context exceeds local reference budget")
    # Placeholder only for native framing; never sent as provider token IDs.
    return {"prompt_token_ids": [0], "additional_information": {**info, PAYLOAD_KEY: encoded},
            "model_intermediate_buffer": {PAYLOAD_KEY: encoded}}


def request_payload(request):
    native = getattr(request, "model_intermediate_buffer", None) or {}
    raw = native.get(PAYLOAD_KEY)
    if raw is None:
        extra = getattr(request, "additional_information", None)
        if isinstance(extra, dict):
            raw = extra.get(PAYLOAD_KEY)
        else:
            raw = getattr(getattr(extra, "entries", {}).get(PAYLOAD_KEY), "scalar_data", None)
    if not isinstance(raw, str):
        raise RemoteLLMError("Remote LLM requires a structured Cascade turn")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        raise RemoteLLMError("Invalid structured Cascade turn")
    return payload


def build_body(config, payload, params):
    if (getattr(params, "n", 1) != 1 or getattr(params, "logprobs", None) is not None
            or getattr(params, "prompt_logprobs", None) is not None):
        raise RemoteLLMError("Remote LLM supports one completion without logprobs")
    body = {"model": config.model, "messages": payload["messages"], "stream": True}
    for key in ("temperature", "top_p", "presence_penalty", "frequency_penalty", "max_tokens"):
        value = getattr(params, key, None)
        if value is not None:
            body[key] = value
    if payload.get("tools"):
        body.update(tools=payload["tools"], tool_choice="auto")
    if config.include_usage:
        body["stream_options"] = {"include_usage": True}
    if config.vllm_params:
        for key in ("top_k", "min_p", "repetition_penalty"):
            value = getattr(params, key, None)
            if value is not None:
                body[key] = value
        body["chat_template_kwargs"] = {"enable_thinking": False}
    return body


@dataclass
class StreamEvent:
    text: str
    finish: str | None = None
    calls: list = field(default_factory=list)
    usage: dict | None = None


class StreamDecoder:
    def __init__(self, request_id, tools):
        self.request_id = request_id
        self.allowed = {t["function"]["name"] for t in tools}
        self.text = ""
        self.parts = {}
        self.finish = None
        self.usage = None

    def feed(self, chunk):
        if not isinstance(chunk, dict) or chunk.get("error"):
            raise RemoteLLMError("Remote LLM returned a stream error")
        usage = chunk.get("usage")
        if isinstance(usage, dict):
            self.usage = {k: usage[k] for k in ("prompt_tokens", "completion_tokens")
                          if type(usage.get(k)) is int and usage[k] >= 0}
        choices = chunk.get("choices", [])
        if not isinstance(choices, list) or len(choices) > 1:
            raise RemoteLLMError("Invalid remote LLM choice count")
        if not choices:
            return None
        choice = choices[0]
        if not isinstance(choice, dict) or choice.get("index", 0) != 0 or self.finish is not None:
            raise RemoteLLMError("Invalid remote LLM choice")
        delta = choice.get("delta") or {}
        if not isinstance(delta, dict):
            raise RemoteLLMError("Invalid remote LLM delta")
        # Ignore reasoning_content and provider tool syntax, not answer content.
        content = delta.get("content")
        if content is not None and not isinstance(content, str):
            raise RemoteLLMError("Remote LLM returned non-text content")
        if content:
            self.text += content
            if len(self.text) > MAX_EVENT:
                raise RemoteLLMError("Remote LLM response exceeded size limit")
        fragments = delta.get("tool_calls") or []
        if not isinstance(fragments, list):
            raise RemoteLLMError("Invalid remote tool calls")
        for fragment in fragments:
            if not isinstance(fragment, dict):
                raise RemoteLLMError("Invalid remote tool fragment")
            i = fragment.get("index")
            if type(i) is not int or not 0 <= i < 32 or fragment.get("type", "function") != "function":
                raise RemoteLLMError("Invalid remote tool index or type")
            part = self.parts.setdefault(i, {"name": "", "arguments": ""})
            fn = fragment.get("function") or {}
            if not isinstance(fn, dict):
                raise RemoteLLMError("Invalid remote tool function")
            for key in ("name", "arguments"):
                value = fn.get(key)
                if value is not None:
                    if not isinstance(value, str):
                        raise RemoteLLMError("Invalid remote tool field")
                    part[key] += value
            if len(part["name"]) > 128 or len(part["arguments"]) > MAX_ARGS:
                raise RemoteLLMError("Remote tool exceeded size limit")
        reason = choice.get("finish_reason")
        if reason is not None:
            if reason not in {"stop", "length", "tool_calls"}:
                raise RemoteLLMError("Remote LLM returned an unsupported finish reason")
            self.finish = reason
        return StreamEvent(self.text) if content else None

    def terminal(self):
        if self.finish is None:
            raise RemoteLLMError("Remote LLM stream ended without a finish reason")
        if (self.finish == "tool_calls" and not self.parts) or (self.finish == "length" and self.parts):
            raise RemoteLLMError("Incomplete remote tool call")
        calls = []
        for i, part in sorted(self.parts.items()):
            try:
                args = json.loads(part["arguments"])
            except ValueError:
                raise RemoteLLMError("Invalid remote tool arguments") from None
            if part["name"] not in self.allowed or not isinstance(args, dict):
                raise RemoteLLMError("Remote LLM requested an undeclared or invalid tool")
            digest = hashlib.sha256(f"{self.request_id}:{i}".encode()).hexdigest()[:24]
            calls.append({"call_id": "call_" + digest, "name": part["name"],
                          "arguments": json.dumps(args, ensure_ascii=False)})
        return StreamEvent(self.text, self.finish, calls, self.usage)


async def stream_chat(config, payload, params, request_id, *, transport=None):
    import httpx
    body = build_body(config, payload, params)
    headers = {"Accept": "text/event-stream"}
    if config.api_key:
        headers["Authorization"] = "Bearer " + config.api_key
    decoder = StreamDecoder(request_id, payload.get("tools", []))
    try:
        async with asyncio.timeout(config.timeout):
            async with httpx.AsyncClient(timeout=config.timeout, follow_redirects=False,
                                         trust_env=False, transport=transport) as client:
                async with client.stream("POST", config.base_url + "/chat/completions",
                                         json=body, headers=headers) as response:
                    if response.status_code != 200:
                        raise RemoteLLMError(f"Remote LLM HTTP {response.status_code}")
                    if "text/event-stream" not in response.headers.get("content-type", "").lower():
                        raise RemoteLLMError("Remote LLM did not return an SSE stream")
                    data = []
                    size = 0
                    async for line in response.aiter_lines():
                        if line.startswith("data:"):
                            data.append(line[5:].lstrip(" "))
                            size += len(line)
                            if size > MAX_EVENT:
                                raise RemoteLLMError("Remote SSE event exceeded size limit")
                        elif not line and data:
                            raw = "\n".join(data)
                            data.clear()
                            size = 0
                            if raw == "[DONE]":
                                break
                            event = decoder.feed(json.loads(raw))
                            if event is not None:
                                yield event
                    if data:
                        raw = "\n".join(data)
                        if raw != "[DONE]":
                            event = decoder.feed(json.loads(raw))
                            if event is not None:
                                yield event
        yield decoder.terminal()
    except asyncio.CancelledError:
        raise
    except RemoteLLMError:
        raise
    except TimeoutError:
        raise RemoteLLMError("Remote LLM timed out") from None
    except Exception as exc:
        raise RemoteLLMError("Remote LLM transport/protocol failure (" + type(exc).__name__ + ")") from None
