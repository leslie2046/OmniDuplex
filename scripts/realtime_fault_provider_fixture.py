"""In-process-only HTTP/SSE test provider. Never use as a deployable service."""

import asyncio
from collections import Counter
import json
import re

import uvicorn
from starlette.applications import Starlette
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from realtime_acceptance_faults import FAULT_PROMPT, FOLLOWUP_PREFIX, PEER_PREFIX

PROVIDER_PRIVATE = "fixture-upstream-private-503-body"
MALFORMED_PRIVATE = "broken-private"
CANCEL_PROMPT = "R01_SYNTHETIC_CANCEL"
PEER_CODE = "PEER_OK"
PARTIAL = "partial"
MODEL = "fixture"
PATH = "/v1/chat/completions"
MAX_REQUESTS = 8
MAX_BODY_BYTES = 2048


def sse_delta(value):
    return ("data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": value},
                                             "finish_reason": None}]}) + "\n\n").encode()


STOP = b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'


class FaultProviderFixture:
    """Fixed, ephemeral 127.0.0.1 endpoint, no credentials, tools, or external calls.

    Optional peer barrier is owned by the calling test. A deadline always bounds
    it, even when a test fails before releasing the event.
    """

    def __init__(self, *, partial=False, synchronize_peer=False):
        if type(partial) is not bool or type(synchronize_peer) is not bool:
            raise ValueError("Invalid fixture mode")
        self.partial = partial
        self.synchronize_peer = synchronize_peer
        self.peer_started = asyncio.Event()
        self.failure_seen = asyncio.Event()
        self.cancel_started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.server = self.task = None
        self.requests = self.rejected = 0
        self.counts = Counter()

    async def __aenter__(self):
        if self.server is not None:
            raise RuntimeError("Fixture already running")
        app = Starlette(routes=[Route(PATH, self._request, methods=["POST"])])
        config = uvicorn.Config(app, host="127.0.0.1", port=0, access_log=False,
                                log_level="critical", log_config=None,
                                lifespan="off", timeout_keep_alive=1,
                                limit_concurrency=8, timeout_graceful_shutdown=1)
        self.server = uvicorn.Server(config)
        self.task = asyncio.create_task(self.server.serve())
        try:
            async with asyncio.timeout(3):
                while not self.server.started:
                    if self.task.done():
                        await self.task
                        raise RuntimeError("Fixture startup failed")
                    await asyncio.sleep(.01)
            port = self.server.servers[0].sockets[0].getsockname()[1]
            self.base_url = f"http://127.0.0.1:{port}/v1"
            return self
        except BaseException:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            raise

    async def __aexit__(self, *_):
        self.server.should_exit = True
        try:
            await asyncio.wait_for(self.task, 3)
        finally:
            self.server = self.task = None

    def _reject(self, code=400):
        self.rejected += 1
        return Response(status_code=code)

    async def _request(self, request):
        self.requests += 1
        if self.requests > MAX_REQUESTS:
            return self._reject(429)
        if request.headers.getlist("authorization") or request.url.query:
            return self._reject(403)
        if request.headers.get("content-type") != "application/json":
            return self._reject()
        try:
            body = bytearray()
            async with asyncio.timeout(2):
                async for chunk in request.stream():
                    if len(body) + len(chunk) > MAX_BODY_BYTES:
                        return self._reject(413)
                    body.extend(chunk)
            data = json.loads(body)
            if (not isinstance(data, dict)
                    or set(data) - {"model", "messages", "stream", "stream_options", "max_tokens"}
                    or data.get("model") != MODEL or data.get("stream") is not True
                    or data.get("stream_options", {"include_usage": True}) != {"include_usage": True}
                    or type(data.get("max_tokens", 16)) is not int
                    or not 1 <= data.get("max_tokens", 16) <= 64):
                return self._reject()
            messages = data.get("messages")
            if not isinstance(messages, list) or len(messages) != 1:
                return self._reject()
            user = messages[0]
            if (not isinstance(user, dict) or set(user) != {"role", "content"}
                    or user.get("role") != "user" or not isinstance(user.get("content"), str)):
                return self._reject()
            prompt = user["content"]
            if prompt == FAULT_PROMPT:
                kind, answer = "fault", None
            elif prompt == CANCEL_PROMPT:
                kind, answer = "cancel", None
            elif prompt == PEER_PREFIX + PEER_CODE:
                kind, answer = "peer", PEER_CODE
            elif prompt.startswith(FOLLOWUP_PREFIX) and re.fullmatch(
                    r"OD[0-9A-F]{16}", prompt.removeprefix(FOLLOWUP_PREFIX)):
                kind, answer = "recovery", prompt.removeprefix(FOLLOWUP_PREFIX)
            else:
                return self._reject()
            self.counts[kind] += 1
            # Retain only bounded counters/flags. No real prompt, headers or IDs.
            del body, data, messages, user, prompt
            if kind == "fault":
                if self.synchronize_peer:
                    await asyncio.wait_for(self.peer_started.wait(), 3)
                if not self.partial:
                    return Response(PROVIDER_PRIVATE.encode(), status_code=503)
            elif kind == "peer":
                self.peer_started.set()
                if self.synchronize_peer:
                    await asyncio.wait_for(self.failure_seen.wait(), 3)
        except (ValueError, TypeError, TimeoutError):
            return self._reject()
        return StreamingResponse(self._stream(kind, answer), media_type="text/event-stream")

    async def _stream(self, kind, answer):
        if kind == "fault":
            yield sse_delta(PARTIAL)
            await asyncio.sleep(.03)
            yield ("data: " + MALFORMED_PRIVATE + "\n\n").encode()
            return
        if kind == "cancel":
            try:
                yield sse_delta(PARTIAL)
                self.cancel_started.set()
                # The caller should cancel the stage; never generate unbounded data.
                await asyncio.sleep(5)
            finally:
                self.cancelled.set()
            return
        yield sse_delta(answer)
        await asyncio.sleep(.02)
        yield STOP
