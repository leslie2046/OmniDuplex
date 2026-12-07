"""OpenAI-compatible Thinker transport, independent of AURA stage scheduling."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import AsyncIterator
from urllib.parse import urlsplit


@dataclass(frozen=True)
class ThinkerConfig:
    backend: str = "external"
    base_url: str = "http://127.0.0.1:8099/v1"
    model: str = "qwen3.8-27b-int4"
    api_key: str = field(default="", repr=False)
    temperature: float = 0.3
    max_tokens: int = 2049
    timeout: float = 120.0

    def __post_init__(self):
        if self.backend not in {"native", "external"}:
            raise ValueError("THINKER_BACKEND must be native or external")
        url = urlsplit(self.base_url)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("THINKER_BASE_URL must be an HTTP(S) API root without credentials, query or fragment")
        if not self.model.strip() or not 0 <= self.temperature <= 2 or not 1 <= self.max_tokens <= 131072 or not 0 < self.timeout <= 600:
            raise ValueError("Invalid Thinker model or generation settings")

    @classmethod
    def from_env(cls):
        return cls(
            backend=os.getenv("THINKER_BACKEND", "external"),
            base_url=os.getenv("THINKER_BASE_URL", "http://127.0.0.1:8099/v1"),
            model=os.getenv("THINKER_MODEL", "qwen3.8-27b-int4"),
            api_key=os.getenv("THINKER_API_KEY", ""),
            temperature=float(os.getenv("THINKER_TEMPERATURE", "0.3")),
            max_tokens=int(os.getenv("THINKER_MAX_TOKENS", "2049")),
            timeout=float(os.getenv("THINKER_TIMEOUT", "120")),
        )


@dataclass(frozen=True)
class ThinkerEvent:
    kind: str
    text: str = ""
    index: int = 0
    call_id: str = ""
    name: str = ""
    arguments: str = ""
    finish_reason: str = ""


def decode_chunk(chunk: dict) -> list[ThinkerEvent]:
    if chunk.get("error"):
        raise RuntimeError("Thinker returned an error event")
    events = []
    for choice in chunk.get("choices") or []:
        if choice.get("index", 0) != 0:
            continue
        delta = choice.get("delta") or {}
        if delta.get("content"):
            if not isinstance(delta["content"], str):
                raise ValueError("Unsupported non-text Thinker delta")
            events.append(ThinkerEvent("text", text=delta["content"]))
        for call in delta.get("tool_calls") or []:
            fn = call.get("function") or {}
            events.append(ThinkerEvent("tool_delta", index=call["index"],
                call_id=call.get("id") or "", name=fn.get("name") or "",
                arguments=fn.get("arguments") or ""))
        if choice.get("finish_reason") is not None:
            events.append(ThinkerEvent("finish", finish_reason=choice["finish_reason"]))
    return events


async def sse_events(lines) -> AsyncIterator[ThinkerEvent]:
    """Decode complete SSE records; reject truncated streams."""
    data = []
    finished = False
    async for line in lines:
        if line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
        elif not line and data:
            payload = "\n".join(data)
            data.clear()
            if payload.strip() == "[DONE]":
                if not finished:
                    raise RuntimeError("Thinker ended without finish_reason")
                return
            for event in decode_chunk(json.loads(payload)):
                if event.kind == "finish":
                    finished = True
                yield event
    if data or not finished:
        raise RuntimeError("Incomplete Thinker stream")


class OpenAIThinker:
    def __init__(self, config: ThinkerConfig):
        self.config = config

    async def stream(self, messages: list[dict], tools: list[dict] | None = None) -> AsyncIterator[ThinkerEvent]:
        """Caller must close the generator on interruption (e.g. contextlib.aclosing)."""
        import httpx
        cfg = self.config
        if cfg.backend != "external":
            raise ValueError("Native mode is handled by the AURA engine")
        headers = {"Accept": "text/event-stream"}
        if cfg.api_key:
            headers["Authorization"] = "Bearer " + cfg.api_key
        payload = {"model": cfg.model, "messages": messages, "stream": True,
                   "temperature": cfg.temperature, "max_tokens": cfg.max_tokens}
        if tools:
            payload["tools"] = tools
        async with httpx.AsyncClient(timeout=httpx.Timeout(cfg.timeout, connect=10.0),
                                     follow_redirects=False) as client:
            async with client.stream("POST", cfg.base_url.rstrip("/") + "/chat/completions",
                                     headers=headers, json=payload) as response:
                if response.status_code != 200:
                    raise RuntimeError(f"Thinker HTTP status {response.status_code}")
                if "text/event-stream" not in response.headers.get("content-type", "").lower():
                    raise RuntimeError("Thinker did not return an SSE stream")
                async for event in sse_events(response.aiter_lines()):
                    yield event
