"""Only an in-process, loopback vLLM TTS test fixture; never deploy as a service."""

import asyncio
import json
import struct
from dataclasses import dataclass

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

RATE = 24000
PATH = "/v1/audio/speech/stream"


@dataclass
class Utterance:
    connection: int
    index: int
    chunks: int = 0
    completed: bool = False
    cancelled: bool = False
    eof: bool = False

    def pcm(self, chunk_ms):
        # Deterministic non-musical test waveform with an identifiable amplitude.
        amplitude = self.connection * 64 + self.index + 1
        sample_pair = struct.pack("<hh", amplitude, -amplitude)
        return sample_pair * (RATE * chunk_ms // 2000)


class PacedTTSFixture:
    """Bounded ephemeral localhost provider with no credentials or retained text."""

    def __init__(self, *, duration_ms=8000, chunk_ms=20, model="test-model",
                 voice="vivian", language="Chinese"):
        if (type(chunk_ms) is not int or chunk_ms not in (20, 40)
                or type(duration_ms) is not int or not chunk_ms <= duration_ms <= 15000
                or duration_ms % chunk_ms):
            raise ValueError("Invalid fixture timing")
        self.duration_ms, self.chunk_ms = duration_ms, chunk_ms
        self.model, self.voice, self.language = model, voice, language
        self.utterances = []
        self.connections = 0
        self.active_connections = 0
        self.rejected = 0
        self.server = None

    async def __aenter__(self):
        if self.server is not None:
            raise RuntimeError("Fixture already started")
        self.server = await serve(self._serve, "127.0.0.1", 0, max_size=8192,
                                  max_queue=4, open_timeout=2, close_timeout=.25,
                                  ping_interval=None)
        port = self.server.sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}/v1"
        self.endpoint = f"ws://127.0.0.1:{port}{PATH}"
        return self

    async def __aexit__(self, *_):
        self.server.close()
        await asyncio.wait_for(self.server.wait_closed(), 3)
        self.server = None

    async def _read(self, ws):
        raw = await asyncio.wait_for(ws.recv(), 20)
        if not isinstance(raw, str):
            raise ValueError
        event = json.loads(raw)
        if not isinstance(event, dict):
            raise ValueError
        return event

    async def _speak(self, ws, record, eof):
        try:
            identity = {"utterance_index": record.index, "sentence_index": 0}
            await ws.send(json.dumps({"type": "audio.start", "format": "pcm",
                                      "channels": 1, "sample_rate": RATE, **identity}))
            pcm = record.pcm(self.chunk_ms)
            count = self.duration_ms // self.chunk_ms
            loop = asyncio.get_running_loop()
            started = loop.time()
            for frame in range(count):
                deadline = started + (frame + 1) * self.chunk_ms / 1000
                # No catch-up bursts after event-loop stalls.
                await asyncio.sleep(max(self.chunk_ms / 1000, deadline - loop.time()))
                await ws.send(pcm)
                record.chunks += 1
            await asyncio.wait_for(eof.wait(), 5)
            await ws.send(json.dumps({"type": "audio.done", "total_bytes": len(pcm) * count,
                                      **identity}))
            await ws.send(json.dumps({"type": "session.done", "total_sentences": 1,
                                      "utterance_index": record.index}))
            record.completed = True
        except (ConnectionClosed, TimeoutError):
            await ws.close(code=1008)
        finally:
            if not record.completed:
                record.cancelled = True

    async def _serve(self, ws):
        # No configurable bind address, no real key accepted, bounded work.
        if (ws.request.path != PATH or ws.request.headers.get_all("Authorization")
                or self.connections >= 16 or self.active_connections >= 4):
            self.rejected += 1
            await ws.close(code=1008)
            return
        self.connections += 1
        self.active_connections += 1
        connection = self.connections
        task = record = eof = None
        try:
            config = await self._read(ws)
            if config != {"type": "session.config", "model": self.model,
                          "voice": self.voice, "language": self.language,
                          "task_type": "CustomVoice", "model_input_mode": "incremental",
                          "text_input_mode": "commitment", "split_granularity": "none",
                          "stream_audio": True, "response_format": "pcm"}:
                raise ValueError
            index = text_count = total_chars = 0
            while True:
                event = await self._read(ws)
                if task is not None and task.done():
                    await task
                    if not record.completed:
                        return
                    task = record = eof = None
                    text_count = total_chars = 0
                    index += 1
                kind = event.get("type")
                if kind == "session.close" and set(event) == {"type"}:
                    await ws.close()
                    return
                if kind == "input.text" and set(event) == {"type", "text"}:
                    value = event["text"]
                    if (not isinstance(value, str) or not 1 <= len(value) <= 1024
                            or text_count >= 32 or total_chars + len(value) > 8192
                            or index >= 8 or (record is not None and record.eof)):
                        raise ValueError
                    text_count += 1
                    total_chars += len(value)
                    if task is None:
                        record = Utterance(connection, index)
                        self.utterances.append(record)
                        eof = asyncio.Event()
                        task = asyncio.create_task(self._speak(ws, record, eof))
                    # Only lengths and state are retained; never synthesize/echo text.
                    del value
                elif (kind == "input.done" and set(event) == {"type"}
                      and record is not None and not record.eof):
                    record.eof = True
                    eof.set()
                else:
                    raise ValueError
        except ConnectionClosed:
            pass
        except (ValueError, TimeoutError, TypeError):
            self.rejected += 1
            await ws.close(code=1008)
        finally:
            if task is not None:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                if not record.completed:
                    record.cancelled = True
            self.active_connections -= 1
