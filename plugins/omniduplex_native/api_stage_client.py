"""Request-owned API stream client; no local model weights or GPU executor."""
import asyncio
from contextlib import aclosing
from dataclasses import dataclass
from omniduplex_native.api_llm import ApiLLMError, stream_chat


@dataclass
class StageEvent:
    request_id: str
    output: object = None
    error: str | None = None
    recoverable: bool = False


class ApiStageClient:
    """Own one HTTP task per request and fence queued output on cancellation.

    All asynchronous methods must run on the orchestrator event loop.
    The native pool integration is intentionally separate from this transport.
    """
    def __init__(self, config, *, stream=stream_chat):
        self.config = config
        self._stream = stream
        self._tasks = {}
        self._active = {}
        self.outputs_queue = asyncio.Queue(maxsize=128)
        self._closed = False

    async def add_request_async(self, request_id, messages, *, tools=(), sampling=None, route=None, timing=None):
        options = {"tools": tools, "sampling": sampling}
        if route is not None:
            options["route"] = route
        if timing is not None:
            timing.mark("head_dispatch_ms")
            options["timing"]=timing
        self.start_stream(request_id, messages, **options)

    def start_stream(self, request_id, *args, **options):
        self.check_health()
        if request_id in self._active:
            raise ValueError("Duplicate API stage request")
        fence = object()
        self._active[request_id] = fence
        task = asyncio.create_task(self._run(request_id, fence, args, options))
        self._tasks[request_id] = task

    stage_name = "Remote LLM"
    error_type = ApiLLMError

    async def _run(self, request_id, fence, args, options):
        try:
            async with aclosing(self._stream(self.config, *args, **options)) as stream:
                async for output in stream:
                    if self._active.get(request_id) is not fence:
                        return
                    await self.outputs_queue.put((fence, StageEvent(request_id, output)))
                    if getattr(output, "finish_reason", None) is not None:
                        return
            # A transport that silently ends must not leave a native request active.
            if self._active.get(request_id) is fence:
                await self.outputs_queue.put((fence, StageEvent(request_id,
                    error=f"{self.stage_name} stream ended without completion", recoverable=True)))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error = str(exc) if isinstance(exc, self.error_type) else f"{self.stage_name} request failed"
            if self._active.get(request_id) is fence:
                await self.outputs_queue.put((fence, StageEvent(request_id, error=error,
                                                                recoverable=isinstance(exc, self.error_type))))
        finally:
            if self._tasks.get(request_id) is asyncio.current_task():
                self._tasks.pop(request_id, None)

    async def get_output_async(self):
        while True:
            fence, event = await self.outputs_queue.get()
            if self._active.get(event.request_id) is not fence:
                continue
            if event.error is not None or getattr(event.output, "finish_reason", None) is not None:
                self._active.pop(event.request_id, None)
            return event

    async def abort_requests_async(self, request_ids):
        tasks = []
        for rid in request_ids:
            self._active.pop(rid, None)
            task = self._tasks.pop(rid, None)
            if task is not None:
                task.cancel()
                if task is not asyncio.current_task():
                    tasks.append(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def check_health(self):
        if self._closed:
            raise RuntimeError("API stage client is closed")

    def shutdown(self):
        self._closed = True
        self._active.clear()
        for task in self._tasks.values():
            if not task.done():
                task.get_loop().call_soon_threadsafe(task.cancel)
        self._tasks.clear()

    async def aclose(self):
        self._closed = True
        await self.abort_requests_async(list(self._active.keys() | self._tasks.keys()))

    def get_payload_sender_info(self):
        return None

    def get_kv_sender_info(self, **kwargs):
        return None

    async def append_text_async(self, update):
        raise NotImplementedError("API LLM accepts committed turns only")
