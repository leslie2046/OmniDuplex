"""Official Volcengine Realtime JSON speech-to-text protocol (manual turn ownership).

https://docs.volcengine.com/docs/doubao-voice/real-time-speech-recognition?lang=zh
The external socket belongs to one accepted Head input, not the Realtime call.
No credentials, audio, or transcript are logged.
"""
import asyncio
from array import array
import base64
from dataclasses import dataclass, field
import json
import logging
import math
import sys
import socket as network_socket
import ssl
from uuid import uuid4
from time import perf_counter

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from omniduplex_native.api_asr import (
    ApiASRError, ApiASRProtocolError, ApiASRTimeout, MAX_TEXT_BYTES, transcript,
)

from omniduplex_native.asr_model_profiles import asr_presets, streaming_model, validated_parameters

# Compatibility alias for the existing single-model adapter/test API; actual
# request identity always comes from the admitted model declaration.
MODEL = next(iter(asr_presets().get("volcengine", ())), None)
ROOT = "https://openspeech.bytedance.com"
ENDPOINT = "wss://openspeech.bytedance.com/api/v3/speech-to-text/realtime"
FRAME_BYTES = 320 * 4  # 20 ms mono, float32 input
MAX_FRAME_BYTES = 1600 * 4  # 100 ms
MAX_EVENT_BYTES = 256 * 1024
MAX_ITEMS = 128
INIT_TIMEOUT = 5
FINAL_TIMEOUT = 10
MAX_STREAM_SECONDS = 120  # bounded local task, not a provider limit
APPEND = "input_audio_buffer.append"
COMMIT = "input_audio_buffer.commit"
SUBCOMMIT = object()
MIN_SUBCOMMIT_BYTES = 20 * 16000 * 4
MIN_MANUAL_BYTES = 300 * 16 * 4
# In manual mode the documented automatic segment window starts at 50s.
# Beyond that boundary or after any subcommit, only session.close proves the tail.
AUTO_SEGMENT_MIN_BYTES = 50 * 16000 * 4
RECOVERABLE_COMMIT_CODES = frozenset({"input_audio_buffer_commit_empty", "input_audio_buffer_commit_capacity"})
CLOSE = "session.close"
PARTIAL = "conversation.item.input_audio_transcription.partial"
COMPLETED = "conversation.item.input_audio_transcription.completed"
DEFAULTS = {
    "delay": "high",
    "enable_itn": True,
    "enable_punc": True,
    "enable_ddc": False,
    "enable_accelerate_text": False,
}
BOOL_FIELDS = frozenset(DEFAULTS) - {"delay"}
# Never echo an upstream response body, arbitrary code/param string, or
# exception text: those may contain transcript data, credentials or PII.
ERROR_TYPES = frozenset({"invalid_request_error", "server_error", "authentication_error",
                         "authorization_error", "rate_limit_error"})
ERROR_CODES = RECOVERABLE_COMMIT_CODES | frozenset({
    "missing_required_parameter", "unknown_parameter", "invalid_type", "invalid_value",
    "model_not_found", "session_conflict", "empty_audio", "unsupported_audio_format",
    "invalid_audio", "audio_input_timeout", "session_closed", "session_expired",
    "internal_error", "audio_decoder_error", "audio_processing_error", "server_overloaded",
})
ERROR_FIELDS = frozenset({
    "type", "event_id", "session", "session.type", "session.audio", "session.audio.input",
    "session.audio.input.format", "session.audio.input.format.type",
    "session.audio.input.format.rate", "session.audio.input.transcription",
    "session.audio.input.transcription.model", "session.audio.input.transcription.delay",
    "session.audio.input.turn_detection", "extension", "extension.request", "audio",
    *("extension.request." + k for k in BOOL_FIELDS | {"output_zh_variant"}),
})
LOGGER = logging.getLogger("uvicorn.error")


def error_fields(event):
    """Only documented, bounded fields can reach operational logs."""
    detail = event.get("error")
    if not isinstance(detail, dict):
        return "unknown", "unknown", None
    category, code, param = (detail.get(k) for k in ("type", "code", "param"))
    return (
        category if isinstance(category, str) and category in ERROR_TYPES else "unknown",
        code if isinstance(code, str) and code in ERROR_CODES else "unknown",
        param if isinstance(param, str) and param in ERROR_FIELDS else ("other" if param is not None else None),
    )


class UpstreamRejection(ApiASRProtocolError):
    def __init__(self, event):
        super().__init__("ASR upstream request rejected")
        self.safe_type, self.safe_code, self.safe_param = error_fields(event)
        from omniduplex_native.provider_observation import explicit_error_message
        detail = event.get("error")
        self.safe_message = explicit_error_message(detail.get("message")) if isinstance(detail, dict) else None


def create_fields(params, model=MODEL):
    """Use the documented minimal manual-mode request for default options.

    The provider documents these defaults. Omit rather than send redundant
    extension options; a non-default application choice is always forwarded.
    """
    fields = {"session": {
        "type": "transcription",
        "audio": {"input": {
            "format": {"type": "pcm", "rate": 16000},
            "transcription": {"model": model, "delay": params["delay"]},
            "turn_detection": None,
        }},
    }}
    overrides = {k: v for k, v in params.items() if k != "delay" and v != DEFAULTS.get(k)}
    if overrides:
        fields["extension"] = {"request": overrides}
    return fields



def validate_parameters(parameters, model=MODEL):
    if not streaming_model(model, "volcengine"):
        raise ValueError("Invalid streaming ASR model")
    # Official protocol fields/defaults remain hard boundaries independently
    # of the user-visible declaration; schema cannot invent wire fields.
    result = validated_parameters(model, parameters)
    if set(result) - (set(DEFAULTS) | {"output_zh_variant"}) or "delay" not in result:
        raise ValueError("Invalid streaming ASR parameters")
    for name, value in result.items():
        if name in BOOL_FIELDS and type(value) is not bool:
            raise ValueError("Invalid streaming ASR parameter")
        if name == "delay" and value not in ("low", "medium", "high"):
            raise ValueError("Invalid ASR delay")
        if name == "output_zh_variant" and value not in ("traditional", "tw", "hk"):
            raise ValueError("Invalid ASR Chinese variant")
    return result


def encode_pcm(raw):
    if not raw or len(raw) % 4 or len(raw) > MAX_FRAME_BYTES:
        raise ApiASRProtocolError("Invalid streaming ASR audio frame")
    a = array("f")
    a.frombytes(raw)
    if sys.byteorder != "little":
        a.byteswap()
    if not all(math.isfinite(x) for x in a):
        raise ApiASRProtocolError("Invalid streaming ASR samples")
    out = array("h", (round(max(-1.0, min(1.0, x)) * 32767) for x in a))
    if sys.byteorder != "little":
        out.byteswap()
    return base64.b64encode(out.tobytes()).decode("ascii")


async def send(socket, kind, *, event_id=None, **fields):
    await socket.send(json.dumps({"type": kind, "event_id": event_id or uuid4().hex, **fields},
                                 ensure_ascii=False, separators=(",", ":")))


def read_event(raw):
    if type(raw) is not str or len(raw.encode("utf-8")) > MAX_EVENT_BYTES:
        raise ApiASRProtocolError("Invalid ASR event frame")
    try:
        event = json.loads(raw)
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise ValueError
        return event
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise ApiASRProtocolError("Invalid ASR event") from None


def item_id(value, nullable=False):
    if nullable and value is None:
        return value
    if not isinstance(value, str) or not 1 <= len(value) <= 200:
        raise ApiASRProtocolError("Invalid ASR item")
    return value


@dataclass
class Segments:
    """Accumulate complete snapshots, never concatenate repeated revisions.

    The committed chain is canonical; provider item IDs remain private.
    """
    anchor: str | None = None
    previous: dict = field(default_factory=dict)
    partial: dict = field(default_factory=dict)
    final: dict = field(default_factory=dict)
    observed: list = field(default_factory=list)

    def observe(self, item):
        if item not in self.observed:
            if len(self.observed) >= MAX_ITEMS:
                raise ApiASRProtocolError("Too many ASR segments")
            self.observed.append(item)

    def ingest(self, event):
        kind = event["type"]
        if kind == "input_audio_buffer.committed":
            key = item_id(event.get("item_id"))
            prev = item_id(event.get("previous_item_id"), nullable=True)
            self.observe(key)
            if key in self.previous and self.previous[key] != prev:
                raise ApiASRProtocolError("Conflicting ASR segment order")
            self.previous[key] = prev
        elif kind in (PARTIAL, COMPLETED):
            key = item_id(event.get("item_id"))
            if type(event.get("content_index")) is not int or event["content_index"] != 0:
                raise ApiASRProtocolError("Invalid ASR content index")
            self.observe(key)
            field = "partial_transcript" if kind == PARTIAL else "transcript"
            try:
                value = transcript(event[field])
            except (KeyError, ValueError, TypeError):
                raise ApiASRProtocolError("Invalid ASR transcript") from None
            if kind == PARTIAL:
                if key not in self.final:
                    self.partial[key] = value
            else:
                if key in self.final and self.final[key] != value:
                    raise ApiASRProtocolError("Conflicting ASR final transcript")
                self.final[key] = value
                self.partial.pop(key, None)
        elif kind in ("conversation.item.added", "conversation.item.done"):
            return
        else:
            return

    def _chain(self):
        children = {}
        for key, prev in self.previous.items():
            if prev in children and children[prev] != key:
                raise ApiASRProtocolError("Conflicting ASR segment branch")
            children[prev] = key
        chain = []
        cur = children.get(self.anchor)
        while cur is not None:
            if cur in chain:
                raise ApiASRProtocolError("Cyclic ASR segments")
            chain.append(cur)
            cur = children.get(cur)
        return chain

    def snapshot(self):
        chain = self._chain()
        # A currently spoken item can precede its committed event; show it
        # provisionally in observation order, never establish final order here.
        pending = [x for x in self.observed if x not in chain]
        return self._text(chain + pending, final_only=False)

    def _text(self, chain, final_only):
        parts = [self.final.get(x, "" if final_only else self.partial.get(x, ""))
                 for x in chain]
        # Do not fabricate punctuation; insert a separator only between
        # adjacent Latin word fragments where stripping would join words.
        result = ""
        for part in parts:
            if not part:
                continue
            if result and result[-1].isascii() and result[-1].isalnum() and part[0].isascii() and part[0].isalnum():
                result += " "
            result += part
        if len(result.encode("utf-8")) > MAX_TEXT_BYTES:
            raise ApiASRProtocolError("ASR transcript too large")
        return result

    def finish(self):
        chain = self._chain()
        if (len(chain) != len(self.previous) or set(chain) != set(self.final)
                or set(self.observed) != set(chain)):
            raise ApiASRProtocolError("ASR closed before all segments completed")
        return self._text(chain, final_only=True)


def provider_context(config, connector):
    return connector(ENDPOINT, additional_headers={"X-Api-Key": config.api_key},
                     proxy=None, open_timeout=INIT_TIMEOUT, close_timeout=.25,
                     max_size=MAX_EVENT_BYTES, max_queue=8)


async def initialize_provider(socket, params, model, mark=lambda _: None):
    async with asyncio.timeout(INIT_TIMEOUT):
        await send(socket, "session.create", **create_fields(params, model))
        mark("session_create_sent")
        event = read_event(await socket.recv())
        if event["type"] in ("error", "session.failed"):
            raise UpstreamRejection(event)
        session = event.get("session")
        if event["type"] != "session.created" or not isinstance(session, dict):
            raise ApiASRProtocolError("ASR session initialization rejected")
        item_id(session.get("id"))
        mark("session_created")


async def prepare_provider(config, *, connector=connect):
    """Handshake and session.create only; no audio, commit, or empty flush."""
    if config.provider != "volcengine" or config.base_url != ROOT or not streaming_model(config.model, config.provider) or not config.api_key:
        raise ApiASRProtocolError("Invalid streaming ASR route")
    params = validate_parameters(config.parameters, config.model)
    from omniduplex_native.api_asr_connections import ProviderSocket
    ctx = provider_context(config, connector)
    socket = await ctx.__aenter__()
    connection = ProviderSocket(ctx, socket, preconnected=True)
    try:
        await initialize_provider(socket,params,config.model)
        return connection
    except BaseException:
        await connection.close()
        raise


async def stream(config, frames, on_partial, *, connector=connect, lease=None):
    """Read an async sequence of float32 PCM frames, then flush the same input.

    Partial snapshots are delivered as they are received, independently of
    uploading further audio. A scope lease permits a single proven manual
    boundary: commit, one anchored completed item, then park the same socket.
    Short or ambiguous tails always close; errors never reroute or replay.
    """
    if config.provider != "volcengine" or config.base_url != ROOT or not streaming_model(config.model, config.provider) or not config.api_key:
        raise ApiASRProtocolError("Invalid streaming ASR route")
    params = validate_parameters(config.parameters, config.model)
    closing = asyncio.Event()
    from omniduplex_native.api_asr_connections import ProviderSocket
    connection = lease.connection if lease is not None else None
    reused = connection is not None
    preconnected = reused and connection.preconnected
    segments = Segments(anchor=connection.last_item if reused else None)
    successful = False
    final_mode = None
    final_id = None
    sent = 0
    started = perf_counter()
    timings = {}
    subcommit_ids = set()
    phase = "handshake"
    from omniduplex_native.provider_observation import ProviderObservation
    telemetry = ProviderObservation("asr", config, "websocket")
    telemetry.start()
    outcome = "failed"

    def failure(kind, *, http_status=None, close_code=None, error_type=None, error_code=None, param=None, message=None):
        # Static phase/category labels plus allowlisted metadata only.
        telemetry.error(phase=phase, code=error_code or close_code or kind,
                        status=http_status, error_type=error_type or kind, message=message or kind, reused=reused)
        if phase == "handshake" and connection is None:
            telemetry.emit("provider.connection.failed", phase=phase, http_status=http_status,
                           error_code=error_code or close_code or kind, error_type=error_type or kind, message=kind)
        LOGGER.warning(
            "stream_asr_failure phase=%s kind=%s http_status=%s close_code=%s error_type=%s error_code=%s param=%s",
            phase, kind, http_status, close_code, error_type, error_code, param,
        )

    def mark(name):
        timings.setdefault(name, round((perf_counter() - started) * 1000))
    try:
        async with asyncio.timeout(MAX_STREAM_SECONDS):
            if connection is None:
                ctx = provider_context(config, connector)
                socket = await ctx.__aenter__()
                connection = ProviderSocket(ctx, socket, observation=telemetry)
                telemetry.emit("provider.connection.opened", reused=False)
                if lease is not None:
                    lease.connection = connection
                mark("ws_connected")
                phase = "session_create"
                await initialize_provider(socket,params,config.model,mark)
            else:
                socket = connection.ws
                if not connection.usable or (not preconnected and not connection.last_item):
                    raise ApiASRProtocolError("ASR idle socket unavailable")
                # First actual use, followed by normal validated cross-turn reuse.
                connection.preconnected = False
                connection.observation = telemetry
                telemetry.emit("provider.connection.reused", reused=True)
            phase = "stream"

            async def send_close():
                nonlocal final_mode
                final_mode = "close"
                await send(socket, CLOSE)
                mark("session_close")

            async def upload():
                nonlocal phase, sent, final_mode, final_id
                last_subcommit = 0
                async for frame in frames:
                    if frame is SUBCOMMIT:
                        if sent - last_subcommit >= MIN_SUBCOMMIT_BYTES:
                            event_id = uuid4().hex
                            subcommit_ids.add(event_id)
                            last_subcommit = sent
                            await send(socket, COMMIT, event_id=event_id)
                        continue
                    sent += len(frame)
                    if sent > 16000 * 4 * (MAX_STREAM_SECONDS - FINAL_TIMEOUT):
                        raise ApiASRProtocolError("ASR turn too large")
                    await send(socket, APPEND, audio=encode_pcm(frame))
                    mark("first_audio")
                closing.set()
                phase = "finalize"
                if (lease is not None and lease.valid and not lease.closing.is_set()
                        and not connection.doomed and MIN_MANUAL_BYTES <= sent < AUTO_SEGMENT_MIN_BYTES
                        and not subcommit_ids and not last_subcommit
                        and not segments.previous and len(segments.observed) <= 1):
                    # In this region manual mode has exactly one outstanding
                    # item; a provider auto-submit is not due. Send one commit
                    # instead of closing. No new audio can enter this lease.
                    final_mode = "commit"
                    final_id = uuid4().hex
                    await send(socket, COMMIT, event_id=final_id)
                    mark("provider_commit")
                else:
                    await send_close()

            async def download():
                last_snapshot = None
                while True:
                    event = read_event(await socket.recv())
                    kind = event["type"]
                    if kind in ("error", "session.failed"):
                        error = event.get("error")
                        if (kind == "error" and isinstance(error, dict)
                                and error.get("type") == "invalid_request_error"
                                and error.get("code") in RECOVERABLE_COMMIT_CODES
                                and isinstance(error.get("event_id"), str)):
                            rejected = error["event_id"]
                            if rejected in subcommit_ids or (final_mode == "commit" and rejected == final_id):
                                failure("recoverable_commit_rejection", error_code=error.get("code"))
                            if rejected in subcommit_ids:
                                subcommit_ids.discard(rejected)
                                continue
                            if final_mode == "commit" and rejected == final_id:
                                # A correlated rejection leaves uncommitted
                                # audio at the provider. Flush it with close,
                                # never resend or add fabricated PCM.
                                await send_close()
                                continue
                        if (kind == "session.failed" and final_mode == "close" and isinstance(error, dict)
                                and error.get("code") == "empty_audio" and not segments.observed):
                            return ""
                        raise UpstreamRejection(event)
                    if kind == "session.closed":
                        if final_mode != "close":
                            raise ApiASRProtocolError("ASR provider closed before commit")
                        mark("session_closed")
                        return segments.finish()
                    if kind in (PARTIAL, COMPLETED, "input_audio_buffer.committed"):
                        key = item_id(event.get("item_id"))
                        if key in connection.retired:
                            # Known previous turn: never publish it to this
                            # input, and don't keep a socket with late events.
                            connection.doomed = True
                            continue
                        if not sent:
                            raise ApiASRProtocolError("ASR event before current input")
                        segments.ingest(event)
                        if final_mode == "commit" and len(segments.observed) > 1:
                            # Unexpected split; only explicit close can prove
                            # all audio and the actual tail. No retransmission.
                            await send_close()
                        snapshot = segments.snapshot()
                        if kind == PARTIAL and snapshot:
                            mark("first_partial")
                        if snapshot != last_snapshot and (snapshot or last_snapshot is not None):
                            last_snapshot = snapshot
                            telemetry.partial(snapshot)
                            await on_partial(snapshot)
                        if final_mode == "commit" and len(segments.observed) == 1:
                            chain = segments._chain()
                            if len(chain) == 1 and set(chain) == set(segments.final):
                                result = segments.finish()
                                connection.last_item = chain[0]
                                connection.retired.add(chain[0])
                                lease.reusable = not connection.doomed
                                mark("provider_final")
                                return result

            sender = asyncio.create_task(upload())
            reader = asyncio.create_task(download())
            try:
                done, _ = await asyncio.wait((sender, reader), return_when=asyncio.FIRST_COMPLETED)
                if reader in done:
                    result = reader.result()
                    await sender
                else:
                    sender.result()
                    async with asyncio.timeout(FINAL_TIMEOUT):
                        result = await reader
                successful = True
                outcome = "success" if result else "empty"
                telemetry.result("final", text=result, reused=reused)
                return result
            finally:
                for task in (sender, reader):
                    task.cancel()
                await asyncio.gather(sender, reader, return_exceptions=True)
    except UpstreamRejection as exc:
        failure("upstream_rejected", error_type=exc.safe_type,
                error_code=exc.safe_code, param=exc.safe_param, message=exc.safe_message)
        raise ApiASRProtocolError("Streaming ASR upstream rejected") from None
    except InvalidStatus as exc:
        status = exc.response.status_code
        failure("http_rejected", http_status=status if type(status) is int and 100 <= status <= 599 else None)
        raise ApiASRError("Streaming ASR WebSocket handshake rejected") from None
    except ConnectionClosed as exc:
        code = exc.rcvd.code if exc.rcvd is not None else None
        failure("socket_closed", close_code=int(code) if isinstance(code, int) and not isinstance(code, bool) and 1000 <= code <= 4999 else None)
        raise ApiASRError("Streaming ASR socket closed") from None
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except TimeoutError:
        outcome = "timeout"
        failure("timeout")
        raise ApiASRTimeout("Streaming ASR timeout") from None
    except ssl.SSLError:
        failure("tls_error")
        raise ApiASRError("Streaming ASR TLS failure") from None
    except network_socket.gaierror:
        failure("dns_error")
        raise ApiASRError("Streaming ASR DNS failure") from None
    except OSError:
        failure("network_error")
        raise ApiASRError("Streaming ASR transport failure") from None
    except WebSocketException:
        failure("websocket_protocol_error")
        raise ApiASRError("Streaming ASR WebSocket failure") from None
    except ApiASRProtocolError:
        failure("protocol_error")
        raise
    finally:
        if connection is not None and (lease is None or not successful or not lease.reusable):
            if lease is not None:
                lease.connection = None
            await connection.close(graceful=successful and final_mode == "commit")
        telemetry.finish(outcome, reused=reused)
        LOGGER.info(
            "stream_asr_timing ws_connected_ms=%s session_create_sent_ms=%s session_created_ms=%s first_audio_ms=%s first_partial_ms=%s session_close_ms=%s session_closed_ms=%s total_ms=%d reused=%s provider_commit_ms=%s provider_final_ms=%s preconnected=%s",
            *(timings.get(name) for name in ("ws_connected", "session_create_sent", "session_created",
                                              "first_audio", "first_partial", "session_close", "session_closed")),
            round((perf_counter() - started) * 1000), reused,
            timings.get("provider_commit"), timings.get("provider_final"), preconnected,
        )
