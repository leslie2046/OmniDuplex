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
        self._timings = {}
        self.outputs_queue = asyncio.Queue(maxsize=128)
        self._closed = False

    async def add_request_async(self, request_id, messages, *, tools=(), sampling=None, route=None, timing=None, llm_thinking_parameters=None):
        options = {"tools": tools, "sampling": sampling}
        if route is not None:
            options["route"] = route
        if llm_thinking_parameters is not None:
            options["llm_thinking_parameters"] = llm_thinking_parameters
        if timing is not None:
            timing.stage_owned=True
            timing.mark("head_dispatch_ms")
            options["timing"]=timing
        try:
            self.start_stream(request_id, messages, **options)
        except BaseException as exc:
            if timing is not None:timing.finish("cancelled" if isinstance(exc,asyncio.CancelledError) else "failed")
            raise

    def start_stream(self, request_id, *args, **options):
        self.check_health()
        if request_id in self._active:
            raise ValueError("Duplicate API stage request")
        fence = object()
        self._active[request_id] = fence
        timing=options.get("timing")
        if timing is not None:self._timings[request_id]=(fence,timing)
        task = asyncio.create_task(self._run(request_id, fence, args, options))
        self._tasks[request_id] = task

    stage_name = "Remote LLM"
    error_type = ApiLLMError

    async def _queue(self,fence,event,timing):
        await self.outputs_queue.put((fence,event))
        if timing is not None:
            if getattr(event.output,"text","").strip():timing.mark("head_first_output_enqueued_ms")
            if event.error is not None or getattr(event.output,"finish_reason",None) is not None:
                timing.mark("head_terminal_enqueued_ms")

    async def _run(self, request_id, fence, args, options):
        timing=options.get("timing")
        if timing is not None:timing.mark("head_task_start_ms")
        try:
            async with aclosing(self._stream(self.config, *args, **options)) as stream:
                async for output in stream:
                    if self._active.get(request_id) is not fence:
                        return
                    await self._queue(fence,StageEvent(request_id,output),timing)
                    if getattr(output, "finish_reason", None) is not None:
                        return
            # A transport that silently ends must not leave a native request active.
            if self._active.get(request_id) is fence:
                await self._queue(fence,StageEvent(request_id,
                    error=f"{self.stage_name} stream ended without completion",recoverable=True),timing)
        except asyncio.CancelledError:
            if timing is not None:timing.finish("cancelled")
            raise
        except Exception as exc:
            error = str(exc) if isinstance(exc, self.error_type) else f"{self.stage_name} request failed"
            if self._active.get(request_id) is fence:
                await self._queue(fence,StageEvent(request_id,error=error,
                    recoverable=isinstance(exc,self.error_type)),timing)
        finally:
            if self._tasks.get(request_id) is asyncio.current_task():
                self._tasks.pop(request_id, None)

    async def get_output_async(self):
        while True:
            fence, event = await self.outputs_queue.get()
            if self._active.get(event.request_id) is not fence:
                continue
            terminal=event.error is not None or getattr(event.output,"finish_reason",None) is not None
            owned=self._timings.get(event.request_id)
            if owned is not None and owned[0] is fence:
                timing=owned[1]
                if getattr(event.output,"text","").strip():timing.mark("head_first_output_dequeued_ms")
                if terminal:
                    self._timings.pop(event.request_id,None)
                    timing.mark("head_terminal_dequeued_ms")
                    timing.finish((timing.rpc_outcome or "failed") if event.error is not None else "success")
            if terminal:
                self._active.pop(event.request_id, None)
            return event

    async def abort_requests_async(self, request_ids):
        tasks = []
        timings=[]
        for rid in request_ids:
            self._active.pop(rid, None)
            owned=self._timings.pop(rid,None)
            if owned is not None:timings.append(owned[1])
            task = self._tasks.pop(rid, None)
            if task is not None:
                task.cancel()
                if task is not asyncio.current_task():
                    tasks.append(task)
        try:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            for timing in timings:timing.finish("cancelled")

    def check_health(self):
        if self._closed:
            raise RuntimeError("API stage client is closed")

    def shutdown(self):
        self._closed = True
        self._active.clear()
        for _,timing in list(self._timings.values()):timing.finish("cancelled")
        self._timings.clear()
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
