"""Experimental native vLLM Realtime ASR transport; one socket per audio turn."""
import asyncio
import base64
import hashlib
import json
import logging
import os

import numpy as np

from omniduplex_native.pcm import CommitBuffer
from omniduplex_native.text import qwen_asr_text

logger = logging.getLogger(__name__)


def enabled():
    value = os.environ.get("OMNI_STREAMING_ASR", "0")
    if value not in ("0", "1"):
        raise ValueError("OMNI_STREAMING_ASR must be 0 or 1")
    return value == "1"


def pcm16(raw):
    samples = np.frombuffer(raw, dtype="<f4")
    if not np.isfinite(samples).all():
        raise ValueError("Invalid PCM")
    return np.rint(np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()


class Turn:
    def __init__(self):
        self.queue = asyncio.Queue()
        self.final_sent = False
        self.partial = False
        self.task = asyncio.create_task(self.run())
        self.task.add_done_callback(self.observe)

    @staticmethod
    def observe(task):
        if not task.cancelled() and task.exception() is not None:
            logger.warning("Native streaming ASR failed: %s", type(task.exception()).__name__)

    def append(self, raw):
        if not self.task.done():
            self.queue.put_nowait(pcm16(raw))

    def finish(self):
        self.queue.put_nowait(None)

    def cancel(self):
        self.task.cancel()

    async def run(self):
        import websockets

        url = os.environ.get("OMNI_STREAMING_ASR_URL", "ws://127.0.0.1:8093/v1/realtime")
        model = os.environ.get("OMNI_STREAMING_ASR_MODEL", "Qwen/Qwen3-ASR-0.6B")
        timeout = float(os.environ.get("OMNI_STREAMING_ASR_TIMEOUT_S", "30"))
        async with websockets.connect(url, open_timeout=timeout, close_timeout=2) as ws:
            async def send(**event):
                await ws.send(json.dumps(event))

            hello = json.loads(await asyncio.wait_for(ws.recv(), timeout))
            if hello.get("type") != "session.created":
                raise RuntimeError("Unexpected native ASR handshake")
            await send(type="session.update", model=model)
            await send(type="input_audio_buffer.commit", final=False)

            async def receive():
                while True:
                    event = json.loads(await ws.recv())
                    kind = event.get("type")
                    if kind == "error":
                        raise RuntimeError("Native ASR returned an error")
                    if kind == "transcription.delta" and event.get("delta", "").strip():
                        if not self.final_sent and not self.partial:
                            self.partial = True
                            logger.info("Streaming ASR: nonempty delta before final commit")
                    if kind == "transcription.done":
                        if not self.final_sent:
                            raise RuntimeError("Unexpected ASR terminal before commit")
                        return qwen_asr_text(event.get("text", ""))

            reader = asyncio.create_task(receive())
            try:
                while True:
                    chunk = await self.queue.get()
                    if chunk is None:
                        self.final_sent = True
                        await send(type="input_audio_buffer.commit", final=True)
                        return await asyncio.wait_for(reader, timeout)
                    if reader.done():
                        reader.result()
                        raise RuntimeError("ASR stream ended before commit")
                    await send(type="input_audio_buffer.append",
                               audio=base64.b64encode(chunk).decode("ascii"))
            finally:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)


class StreamingCommitBuffer(CommitBuffer):
    """Keep upstream PCM reservation semantics and match results by exact audio bytes.

    Merged, rolled-back, or failed turns fall back to the existing batch ASR.
    Never reuse a result for a different audio payload.
    """
    def __init__(self):
        super().__init__()
        self.live = None
        self.completed = {}
        self.stream_bytes = 0

    def prepare_append(self, payload, **kwargs):
        before = len(self.buffer)
        result = super().prepare_append(payload, **kwargs)
        raw = bytes(self.buffer[before:])
        if raw:
            if self.live is None:
                self.live = Turn()
                self.stream_bytes = 0
            try:
                self.live.append(raw)
                self.stream_bytes += len(raw)
            except ValueError:
                self.live.cancel()
                self.live = None
                self.stream_bytes = 0
        return result

    def prepare_commit(self, **kwargs):
        reservation = super().prepare_commit(**kwargs)
        turn, self.live = self.live, None
        streamed, self.stream_bytes = self.stream_bytes, 0
        if turn is not None:
            if reservation.payload and streamed == reservation.byte_count and reservation.payload.get("is_speech"):
                digest = hashlib.sha256(reservation._raw).digest()
                old = self.completed.pop(digest, None)
                if old is not None:
                    old.cancel()
                turn.finish()
                self.completed[digest] = turn
                while len(self.completed) > 4:
                    self.completed.pop(next(iter(self.completed))).cancel()
            else:
                turn.cancel()
        return reservation

    async def resolve(self, payload):
        if not isinstance(payload, dict) or not payload.get("audio") or not payload.get("is_speech", True):
            return None
        raw = base64.b64decode(payload["audio"], validate=True)
        turn = self.completed.pop(hashlib.sha256(raw).digest(), None)
        if turn is None:
            logger.info("Streaming ASR: unmatched commit, using batch ASR")
            return None
        try:
            timeout = float(os.environ.get("OMNI_STREAMING_ASR_TIMEOUT_S", "30"))
            text = await asyncio.wait_for(turn.task, timeout)
            if text:
                logger.info("Streaming ASR: final received; precommit_delta=%s", turn.partial)
                return text
        except asyncio.CancelledError:
            if not turn.task.cancelled() or asyncio.current_task().cancelling():
                raise
        except Exception as exc:
            logger.warning("Streaming ASR: falling back to batch (%s)", type(exc).__name__)
        return None

    def discard_uncommitted_prefix(self):
        size = super().discard_uncommitted_prefix()
        if self.live is not None:
            self.live.cancel()
            self.live = None
        self.stream_bytes = 0
        return size

    def clear(self):
        super().clear()
        if self.live is not None:
            self.live.cancel()
            self.live = None
        self.stream_bytes = 0
        for turn in self.completed.values():
            turn.cancel()
        self.completed.clear()
