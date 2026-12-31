"""Qianwen AI Platform and Bailian duplex recognition. One task per Head input."""
import asyncio
import json
import logging
from time import monotonic
from uuid import uuid4

from websockets.exceptions import InvalidStatus, WebSocketException

from .api_asr import ApiASRError, ApiASRProtocolError, ApiASRTimeout, transcript
from .api_asr_connections import ProviderSocket
from .api_asr_protocol import (
    FINAL_TIMEOUT, INIT_TIMEOUT, MAX_EVENT_BYTES, MAX_ITEMS, MAX_STREAM_SECONDS,
    SUBCOMMIT, pcm16,
)
from .asr_model_profiles import streaming_adapter, streaming_platforms, validated_parameters
from .provider_observation import ProviderObservation, safe_code
from .qianwen_api import AudioConnect, audio_endpoint

LOGGER = logging.getLogger("uvicorn.error")


def valid_root(root, model):
    return audio_endpoint(root, streaming_platforms(model)) is not None


def validate_parameters(parameters, model):
    if streaming_adapter(model) != "qianwen_streaming":
        raise ValueError("Invalid Qianwen streaming ASR model")
    return validated_parameters(model, parameters)


def _check(config):
    if config.provider != "qwen" or not valid_root(config.base_url, config.model) or not config.api_key.strip():
        raise ApiASRProtocolError("Invalid Qianwen ASR connection")
    return validate_parameters(config.parameters, config.model)


async def _open(config, connector):
    endpoint = audio_endpoint(config.base_url, streaming_platforms(config.model))
    context = connector(endpoint,
                        additional_headers={"Authorization": "Bearer " + config.api_key},
                        proxy=None, open_timeout=INIT_TIMEOUT, close_timeout=.25,
                        max_size=MAX_EVENT_BYTES, max_queue=8)
    return ProviderSocket(context, await context.__aenter__(), close_session=False)


async def prepare_provider(config, *, connector=AudioConnect):
    # Opening a task here would start its input deadline before the user speaks.
    _check(config)
    connection = await _open(config, connector)
    connection.preconnected = True
    return connection


async def _receive(ws, task_id):
    raw = await ws.recv()
    try:
        if type(raw) is not str or len(raw) > MAX_EVENT_BYTES:
            raise ValueError
        event = json.loads(raw)
        header = event["header"]
        if header["task_id"] != task_id or not isinstance(header["event"], str):
            raise ValueError
        if header["event"] == "task-failed":
            failure = ApiASRProtocolError("Qianwen ASR task rejected")
            failure.provider_code = safe_code(header.get("error_code")) or "task_failed"
            raise failure
        return header["event"], event.get("payload")
    except (TypeError, ValueError, KeyError, RecursionError):
        raise ApiASRProtocolError("Invalid Qianwen ASR event") from None


class Sentences:
    """A result is a replacement snapshot. Only task-finished seals the turn."""
    def __init__(self):
        self.parts = {}
        self.final = set()
        self.text = ""

    def update(self, payload):
        try:
            sentence = payload["output"]["sentence"]
            if not isinstance(sentence, dict):
                raise ValueError
            if sentence.get("heartbeat") is True:
                return
            index = sentence["sentence_id"]
            end = sentence["sentence_end"]
            text = transcript(sentence["text"])
            if type(index) is not int or not 1 <= index <= MAX_ITEMS or type(end) is not bool:
                raise ValueError
            if index in self.final:
                if end and text != self.parts[index]:
                    raise ValueError
                return
            self.parts[index] = text
            if end:
                self.final.add(index)
            # Do not expose a later sentence ahead of a missing predecessor.
            combined = ""
            for i in range(1, len(self.parts) + 1):
                if i not in self.parts:
                    break
                part = self.parts[i]
                if (combined and part and combined[-1].isascii() and combined[-1].isalnum()
                        and part[0].isascii() and part[0].isalnum()):
                    combined += " "
                combined += part
            self.text = transcript(combined)
        except (ValueError, KeyError, TypeError):
            raise ApiASRProtocolError("Invalid Qianwen ASR sentence") from None

    def finish(self):
        if self.final != self.parts.keys() or self.final != set(range(1, len(self.parts) + 1)):
            raise ApiASRProtocolError("Incomplete Qianwen ASR sentences")
        return self.text


async def stream(config, frames, on_partial, *, connector=AudioConnect, lease=None):
    params = _check(config)
    task_id = str(uuid4())
    connection = lease.connection if lease is not None else None
    preconnected = bool(connection and connection.preconnected)
    reused = connection is not None and not preconnected
    observation = ProviderObservation("asr", config, "websocket")
    observation.start()
    start = monotonic()
    marks = {}
    phase = "handshake"
    outcome = "failed"
    sent = 0
    finishing = False

    def mark(label):
        marks.setdefault(label, round((monotonic() - start) * 1000))

    async def send(action, **payload):
        await connection.ws.send(json.dumps({
            "header": {"action": action, "task_id": task_id, "streaming": "duplex"},
            "payload": {"input": {}, **payload},
        }, separators=(",", ":")))

    async def upload():
        nonlocal sent, finishing, phase
        async for frame in frames:
            # Head's optional intra-turn boundary never ends a Qianwen task.
            if frame is SUBCOMMIT:
                continue
            sent += len(frame)
            if sent > 16000 * 4 * (MAX_STREAM_SECONDS - FINAL_TIMEOUT):
                raise ApiASRProtocolError("Qianwen ASR input too large")
            await connection.ws.send(pcm16(frame))
            mark("first_audio")
        if not sent:
            raise ApiASRProtocolError("Missing Qianwen ASR audio")
        phase = "finalize"
        finishing = True
        await send("finish-task")
        mark("provider_commit")

    async def download():
        sentences = Sentences()
        while True:
            kind, payload = await _receive(connection.ws, task_id)
            if kind == "task-finished" and finishing:
                mark("provider_final")
                return sentences.finish()
            if kind != "result-generated" or not sent:
                raise ApiASRProtocolError("Unexpected Qianwen ASR event")
            previous = sentences.text
            sentences.update(payload)
            if sentences.text and previous != sentences.text:
                mark("first_partial")
                await on_partial(sentences.text)

    try:
        async with asyncio.timeout(MAX_STREAM_SECONDS):
            if connection is None:
                connection = await _open(config, connector)
                if lease is not None:
                    lease.connection = connection
                observation.emit("provider.connection.opened", reused=False)
            else:
                if not connection.usable or connection.close_session:
                    raise ApiASRProtocolError("Invalid Qianwen ASR lease")
                connection.preconnected = False
                observation.emit("provider.connection.reused", reused=True)
            connection.observation = observation
            mark("ws_connected")
            phase = "run_task"
            async with asyncio.timeout(INIT_TIMEOUT):
                await send("run-task", task_group="audio", task="asr", function="recognition",
                           model=config.model, parameters={"sample_rate": 16000, "format": "pcm",
                                                           "intermediate_result_enabled": True, **params})
                kind, _ = await _receive(connection.ws, task_id)
                if kind != "task-started":
                    raise ApiASRProtocolError("Qianwen ASR task did not start")
            mark("task_started")
            phase = "stream"
            sender = asyncio.create_task(upload())
            reader = asyncio.create_task(download())
            try:
                done, _ = await asyncio.wait((sender, reader), return_when=asyncio.FIRST_COMPLETED)
                if reader in done:
                    reader.result()
                async with asyncio.timeout(FINAL_TIMEOUT):
                    await sender
                    result = await reader
            finally:
                for task in (sender, reader):
                    task.cancel()
                await asyncio.gather(sender, reader, return_exceptions=True)
            outcome = "success" if result else "empty"
            observation.result("final", reused=reused)
            if lease is not None:
                lease.reusable = lease.valid and not lease.closing.is_set() and connection.usable
            return result
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except TimeoutError:
        outcome = "timeout"
        observation.error(phase=phase, code="timeout", reused=reused)
        raise ApiASRTimeout("Qianwen ASR timeout") from None
    except (OSError, WebSocketException, ApiASRProtocolError) as exc:
        status = exc.response.status_code if isinstance(exc, InvalidStatus) else None
        observation.error(phase=phase, code=getattr(exc, "provider_code", None),
                          error_type=type(exc).__name__, status=status, reused=reused)
        if isinstance(exc, ApiASRProtocolError):
            raise
        raise ApiASRError("Qianwen ASR connection failed") from None
    finally:
        if connection is not None and (lease is None or not lease.reusable):
            if lease is not None:
                lease.connection = None
            await connection.close()
        observation.finish(outcome, reused=reused)
        LOGGER.info("stream_asr_timing provider=qwen phase=%s outcome=%s reused=%s preconnected=%s "
                    "ws_connected_ms=%s task_started_ms=%s first_audio_ms=%s first_partial_ms=%s "
                    "provider_commit_ms=%s provider_final_ms=%s total_ms=%d",
                    phase, outcome, reused, preconnected,
                    *(marks.get(k) for k in ("ws_connected", "task_started", "first_audio", "first_partial",
                                            "provider_commit", "provider_final")), round((monotonic()-start)*1000))
