"""Independent committed-turn ASR lifecycle observations.

The pinned native projector wraps unknown internal events as DuplexRawEvent.
Gateway consumes this reserved event before any public/MCP relay. No audio,
provider credentials, routes, transcripts, or provider error bodies are emitted.
"""
import asyncio
from time import perf_counter
from uuid import uuid4

from omniduplex_native.api_asr_worker import EmptyASRTranscript

EVENT = "omniduplex.api_asr.observed"


async def observe_committed(recognize, route, payload, emit, *, epoch, clock=perf_counter):
    attempt = uuid4().hex
    item = payload.get("realtime_item_id")
    item = item if isinstance(item, str) and 0 < len(item) <= 256 else None
    start = clock()

    def report(status, duration=None):
        try:
            emit({"type": EVENT, "epoch": epoch, "attempt_id": attempt,
                  "input_item_id": item, "status": status, "total_ms": duration})
        except Exception:
            # Optional telemetry never changes inference behavior.
            pass

    report("unknown")
    status = "failed"
    try:
        result = await recognize(route, payload)
        status = "succeeded"
        return result
    except EmptyASRTranscript:
        status = "empty"
        raise
    except asyncio.CancelledError:
        status = "cancelled"
        raise
    finally:
        elapsed = (clock() - start) * 1000
        report(status, round(elapsed) if 0 <= elapsed <= 60000 else None)


async def recognize_current_turn(recognize, route, payload, emit, *, epoch, is_current,
                                 check_interval=0.05):
    """Cancel remote recognition once the native turn is no longer current.

    Return None for stale turns, but preserve real failures and external task
    cancellation. Await child cleanup before returning to the submission path.
    """
    if not is_current():
        return None
    task = asyncio.create_task(observe_committed(
        recognize, route, payload, emit, epoch=epoch))
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=check_interval)
            if not is_current():
                return None
            if done:
                return task.result()
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
