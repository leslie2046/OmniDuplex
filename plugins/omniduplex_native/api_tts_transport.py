"""Head-side transport for the native TTS stage."""

import asyncio
from contextlib import aclosing
from dataclasses import dataclass
import json
import httpx

from websockets.asyncio.client import unix_connect
from websockets.exceptions import WebSocketException

from omniduplex_native.api_stage_client import ApiStageClient, StageEvent
from omniduplex_native.api_tts_profile import MAX_TEXT, SOCKET_PATH


class TTSWorkerError(RuntimeError):
    pass


async def close_realtime_tts(session):
    """Best-effort close of the private Worker pool at real session teardown."""
    from omniduplex_native.api_resolver_prewarm import close
    await close(session)
    from omniduplex_native.api_tts_routes import TTS_INFO
    if TTS_INFO not in session.runtime_config:
        return
    try:
        async with asyncio.timeout(0.5), httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(uds=SOCKET_PATH),
                timeout=0.4, trust_env=False, follow_redirects=False) as client:
            response = await client.post("http://tts-api/session/close", json={"session": session.session_id})
            response.raise_for_status()
    except (httpx.HTTPError, OSError, TimeoutError):
        # Worker loss/old version cannot obstruct closing the Realtime session.
        # Provider-side idle and bounded worker sweep remain the fallback.
        return


@dataclass(frozen=True)
class PCMOutput:
    pcm: bytes = b""
    finish_reason: str | None = None
    timings: dict | None = None


async def stream_worker(path, session, initial, updates):
    try:
        async with aclosing(_worker_events(path, session, initial, updates)) as events:
            async for output in events:
                yield output
    except (OSError, TimeoutError, WebSocketException, json.JSONDecodeError):
        raise TTSWorkerError("API TTS worker transport or protocol failure") from None


async def _worker_events(path, session, initial, updates):
    async with unix_connect(path=path, uri="ws://tts-api/synthesize", proxy=None,
                            open_timeout=3, close_timeout=0.25, max_size=2**20, max_queue=4) as socket:
        async def send():
            update = initial
            fields = {"session": session}
            if initial.parameters:
                fields["parameters"] = initial.parameters
            if initial.route:
                fields["route"] = initial.route
            while True:
                await socket.send(json.dumps({**fields, "text": update.text, "done": update.final},
                                             ensure_ascii=False))
                if update.final:
                    return
                fields = {}
                update = await updates.get()

        sender = asyncio.create_task(send())
        try:
            async for data in socket:
                if isinstance(data, bytes):
                    if not data or len(data) % 2:
                        raise TTSWorkerError("Invalid API TTS PCM audio")
                    yield PCMOutput(data)
                else:
                    event = json.loads(data)
                    if not isinstance(event, dict) or event.get("done") is not True:
                        raise TTSWorkerError("API TTS synthesis failed")
                    await sender
                    yield PCMOutput(finish_reason="stop", timings=event.get("timings"))
                    return
        finally:
            if not sender.done():
                sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)


class TTSStageTransport(ApiStageClient):
    stage_name = "API TTS"
    error_type = TTSWorkerError

    def __init__(self, socket_path=SOCKET_PATH, *, stream=stream_worker):
        super().__init__(socket_path, stream=stream)
        self._inputs = {}

    async def add_request_async(self, request_id, session, initial):
        if not initial.text.strip() or len(initial.text) > MAX_TEXT:
            raise ValueError("Invalid API TTS initial text")
        updates = asyncio.Queue(maxsize=128)
        self.start_stream(request_id, session, initial, updates)
        if not initial.final:
            self._inputs[request_id] = updates

    async def append_text_async(self, update):
        # Never wait for a remote sender while polling the native stages.
        rid = update.request_id
        queue = self._inputs.get(rid)
        if queue is None:
            return
        try:
            queue.put_nowait(update)
        except asyncio.QueueFull:
            self._inputs.pop(rid, None)
            task = self._tasks.get(rid)
            if task is None:
                return
            task.cancel()
            fence = self._active[rid]

            async def exhaust():
                try:
                    await asyncio.gather(task, return_exceptions=True)
                    if self._active.get(rid) is fence:
                        await self.outputs_queue.put((fence, StageEvent(rid, error="API TTS input backpressure exceeded", recoverable=True)))
                finally:
                    if self._tasks.get(rid) is asyncio.current_task():
                        self._tasks.pop(rid, None)

            self._tasks[rid] = asyncio.create_task(exhaust())
        else:
            if update.final:
                self._inputs.pop(rid, None)

    async def get_output_async(self):
        event = await super().get_output_async()
        if event.error or event.output.finish_reason:
            self._inputs.pop(event.request_id, None)
        return event

    async def abort_requests_async(self, request_ids):
        for rid in request_ids:
            self._inputs.pop(rid, None)
        await super().abort_requests_async(request_ids)

    def shutdown(self):
        self._inputs.clear()
        super().shutdown()
