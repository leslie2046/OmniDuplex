"""Bounded loopback vLLM TTS test fixture; never deploy as a service."""

import asyncio
import hashlib
import json
import logging
import re
import struct
from collections import Counter
from hmac import compare_digest
from dataclasses import dataclass, field

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

RATE = 24000
PATH = "/v1/audio/speech/stream"
STAGING_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
STAGING_DURATION_MS = 9000
STAGING_TTL_SECONDS = 600
STAGING_TOKEN_PATTERN = re.compile(r"od_fixture_[0-9a-f]{64}")
MAX_TEXT_FRAME_CHARS = 1024
MAX_UTTERANCE_CHARS = 8192


class FixtureRejected(ValueError):
    """Fixed fixture-specific diagnostics; never include input or credentials."""


def private_logger():
    # WebSocket debug logs may include authorization headers or input text.
    # Do not inherit root logging configuration from the enclosing process.
    logger = logging.Logger("omni_fixture.tts", level=logging.CRITICAL + 1)
    logger.propagate = False
    logger.addHandler(logging.NullHandler())
    return logger


@dataclass
class Utterance:
    connection: int
    index: int
    chunks: int = 0
    completed: bool = False
    cancelled: bool = False
    eof: bool = False
    text_frames: int = 0
    text_chars: int = 0
    proof_frame: bytes | None = field(default=None, repr=False)

    def pcm(self, chunk_ms):
        if self.proof_frame is not None:
            return self.proof_frame
        # Deterministic non-musical test waveform with an identifiable amplitude.
        amplitude = self.connection * 64 + self.index + 1
        sample_pair = struct.pack("<hh", amplitude, -amplitude)
        return sample_pair * (RATE * chunk_ms // 2000)


class PacedTTSFixture:
    """Ephemeral localhost provider; offline default rejects all credentials.

    An explicit staging token is synthetic, fixed-format and limited to the
    smaller V04 test budget. No input content or credentials are logged.
    """

    def __init__(self, *, duration_ms=8000, chunk_ms=20, model="test-model",
                 voice="vivian", language="Chinese", staging_token=None, port=0, proof_nonce=None):
        if (type(chunk_ms) is not int or chunk_ms not in (20, 40)
                or type(duration_ms) is not int or not chunk_ms <= duration_ms <= 15000
                or duration_ms % chunk_ms):
            raise ValueError("Invalid fixture timing")
        if staging_token is not None and (
                not isinstance(staging_token, str)
                or STAGING_TOKEN_PATTERN.fullmatch(staging_token) is None
                or (model, voice, language) != (STAGING_MODEL, "vivian", "Chinese")):
            raise ValueError("Invalid synthetic staging fixture configuration")
        if (type(port) is not int or (port != 0 and
                (staging_token is None or not 1024 <= port <= 65535))
                or (proof_nonce is not None and
                    (staging_token is None or not isinstance(proof_nonce, bytes) or len(proof_nonce) != 32))):
            raise ValueError("Invalid staging fixture proof configuration")
        self.port = port
        self._proof_nonce = proof_nonce
        self._expected_bearer = None if staging_token is None else (
            "Bearer " + staging_token).encode("ascii")
        self.max_connections = 16 if staging_token is None else 8
        self.max_active = 4 if staging_token is None else 2
        self.max_utterances = 128 if staging_token is None else 4
        self.duration_ms, self.chunk_ms = duration_ms, chunk_ms
        self.model, self.voice, self.language = model, voice, language
        self.utterances = []
        self.connections = 0
        self.active_connections = 0
        self.rejected = 0
        self.rejection_reasons = Counter()
        self.server = None

    async def __aenter__(self):
        if self.server is not None:
            raise RuntimeError("Fixture already started")
        self.server = await serve(self._serve, "127.0.0.1", self.port, max_size=8192,
                                  max_queue=4, open_timeout=2, close_timeout=.25,
                                  ping_interval=None, logger=private_logger())
        port = self.server.sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}/v1"
        self.endpoint = f"ws://127.0.0.1:{port}{PATH}"
        return self

    async def __aexit__(self, *_):
        self.server.close()
        await asyncio.wait_for(self.server.wait_closed(), 3)
        self.server = None

    def summary(self):
        chunks = sum(record.chunks for record in self.utterances)
        samples = chunks * RATE * self.chunk_ms // 1000
        return {"authorized_connections": self.connections,
                "accepted_utterances": len(self.utterances),
                "completed_utterances": sum(record.completed for record in self.utterances),
                "cancelled_utterances": sum(record.cancelled for record in self.utterances),
                "pcm_samples_sent": samples, "pcm_bytes_sent": samples * 2,
                "rejected": self.rejected, "active_connections": self.active_connections,
                "accepted_text_frames": sum(record.text_frames for record in self.utterances),
                "accepted_text_chars": sum(record.text_chars for record in self.utterances),
                "rejection_reasons": dict(self.rejection_reasons)}

    def _reject(self, reason):
        self.rejected += 1
        self.rejection_reasons[reason] += 1

    def _make_record(self, connection, index):
        frame = None
        if self._proof_nonce is not None:
            # Run-specific, per-utterance non-musical PCM signature. Low
            # amplitude, no input content, no secret token-derived waveform.
            count = RATE * self.chunk_ms // 1000
            seed = self._proof_nonce + struct.pack("<II", connection, index)
            random_bits = hashlib.shake_256(seed).digest(count * 2)
            samples = ((64 + value % 448) * (-1 if value & 0x8000 else 1)
                       for value, in struct.iter_unpack("<H", random_bits))
            frame = struct.pack("<" + "h" * count, *samples)
        return Utterance(connection, index, proof_frame=frame)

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
        except TimeoutError:
            self._reject("eof_timeout")
            await ws.close(code=1008)
        except ConnectionClosed:
            pass
        finally:
            if not record.completed:
                record.cancelled = True

    async def _serve(self, ws):
        # No configurable bind address; only a synthetic staging key or,
        # in offline mode, the absence of an Authorization header is accepted.
        auth = ws.request.headers.get_all("Authorization")
        if self._expected_bearer is None:
            valid_auth = not auth
        else:
            valid_auth = len(auth) == 1 and compare_digest(
                auth[0].encode("utf-8", errors="surrogatepass"), self._expected_bearer)
        if (ws.request.path != PATH or not valid_auth
                or self.connections >= self.max_connections
                or self.active_connections >= self.max_active):
            self._reject("route_or_auth" if ws.request.path != PATH or not valid_auth
                         else "connection_budget")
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
                raise FixtureRejected("invalid_session_config")
            index = total_chars = 0
            while True:
                event = await self._read(ws)
                if task is not None and task.done():
                    await task
                    if not record.completed:
                        return
                    task = record = eof = None
                    total_chars = 0
                    index += 1
                kind = event.get("type")
                if kind == "session.close" and set(event) == {"type"}:
                    await ws.close()
                    return
                if kind == "input.text" and set(event) == {"type", "text"}:
                    value = event["text"]
                    if not isinstance(value, str) or not 1 <= len(value) <= MAX_TEXT_FRAME_CHARS:
                        raise FixtureRejected("invalid_text_frame")
                    if total_chars + len(value) > MAX_UTTERANCE_CHARS:
                        raise FixtureRejected("text_budget")
                    if record is not None and record.eof:
                        raise FixtureRejected("text_after_eof")
                    if index >= 8:
                        raise FixtureRejected("connection_utterance_budget")
                    total_chars += len(value)
                    if task is None:
                        if len(self.utterances) >= self.max_utterances:
                            raise FixtureRejected("utterance_budget")
                        record = self._make_record(connection, index)
                        self.utterances.append(record)
                        eof = asyncio.Event()
                        task = asyncio.create_task(self._speak(ws, record, eof))
                    # Every frame is nonempty; the cumulative character cap
                    # already bounds the number of frames. Do not reject valid
                    # provider fragmentation at an arbitrary 32-frame limit.
                    record.text_frames += 1
                    record.text_chars += len(value)
                    # Only lengths and state are retained; never synthesize/echo text.
                    del value
                elif (kind == "input.done" and set(event) == {"type"}
                      and record is not None and not record.eof):
                    record.eof = True
                    eof.set()
                else:
                    raise FixtureRejected("invalid_event_or_phase")
        except ConnectionClosed:
            pass
        except FixtureRejected as error:
            self._reject(str(error))
            await ws.close(code=1008)
        except TimeoutError:
            self._reject("read_timeout")
            await ws.close(code=1008)
        except (ValueError, TypeError):
            self._reject("invalid_message")
            await ws.close(code=1008)
        finally:
            if task is not None:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                if not record.completed:
                    record.cancelled = True
            self.active_connections -= 1
