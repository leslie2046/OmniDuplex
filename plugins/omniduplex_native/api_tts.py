"""Response-scoped provider transports for the native Cascade TTS worker."""

import asyncio
import base64
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from email.utils import formatdate
import hmac
import json
import logging
import struct
import socket
import ssl
from time import monotonic
from urllib.parse import quote, urlencode, urlsplit
from uuid import uuid4

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException
from websockets.protocol import State

from omniduplex_native import otel_logs
from omniduplex_native.tts_text import SpeechText
from omniduplex_native.provider_observation import ProviderObservation, safe_code, explicit_error_message, attach_error_detail, support_id
from omniduplex_native.api_tts_profile import (
    MAX_TEXT, RATE, parameter_rules, provider_catalog, resolve_parameters, voice_profile,
)


class TTSError(RuntimeError):
    """Provider failures that can be reported without exposing credentials."""


def tts_failure(message, code, detail=None, error_type=None):
    failure = TTSError(message)
    failure.provider_code = safe_code(code)
    failure.provider_message = explicit_error_message(detail)
    failure.provider_error_type = safe_code(error_type)
    return failure


# Seed TTS 3.0 documents these error types/codes. Never log an arbitrary
# upstream string, request body, reason, URL, credential or conversation.
# https://docs.volcengine.com/docs/doubao-voice/seed-tts-3-0-errors
SEED3_ERROR_TYPES = frozenset({
    "validation_error", "invalid_request", "authentication_error", "payment_required",
    "authorization_error", "not_found", "rate_limit_error", "internal_error",
})
SEED3_ERROR_CODES = frozenset({
    "invalid_parameters", "missing_required_field", "invalid_voice_id", "invalid_voice_settings",
    "unsupported_model", "text_too_long", "empty_text", "invalid_text", "invalid_output_format",
    "bad_request", "malformed_json", "invalid_content_type", "request_too_large",
    "invalid_api_key", "missing_api_key", "invalid_authorization_header", "unauthorized",
    "insufficient_credits", "forbidden", "insufficient_permissions", "voice_access_denied",
    "model_access_denied", "voice_not_found", "model_not_found", "pronunciation_dictionary_not_found",
    "rate_limit_exceeded", "concurrent_limit_exceeded", "internal_error",
})
SEED3_ERROR_FIELDS = frozenset({
    "event", "session_id", "model_id", "voice_id", "language_code", "content", "text",
    "output_format", "output_format.format", "output_format.sample_rate", "output_format.bit_rate",
    "voice_settings", "voice_settings.speed", "voice_settings.volume", "voice_settings.pitch",
    "voice_settings.instructions", "voice_settings.similarity_boost", "text_normalization",
    "enable_subtitle", "enable_markdown_filter", "enable_inline_tag",
})


def _seed3_field(value, allowed):
    return value if isinstance(value, str) and value in allowed else "unknown"


class Seed3Failure(TTSError):
    """Safe diagnostic fields survive the synthesis boundary, not raw exceptions."""
    def __init__(self, phase, kind, *, http_status=None, close_code=None, error=None):
        super().__init__("Seed TTS 3.0 synthesis failed")
        detail = error if isinstance(error, dict) else None
        self.phase, self.kind = phase, kind
        self.http_status, self.close_code = http_status, close_code
        self.error_type = _seed3_field(detail.get("type"), SEED3_ERROR_TYPES) if detail is not None else None
        self.error_code = _seed3_field(detail.get("code"), SEED3_ERROR_CODES) if detail is not None else None
        self.provider_message = explicit_error_message(detail.get("message")) if detail is not None else None
        self.provider_request_id = support_id(detail.get("request_id")) if detail is not None else None
        param = detail.get("param") if detail is not None else None
        self.param = _seed3_field(param, SEED3_ERROR_FIELDS) if param is not None else None


@contextmanager
def seed3_guard(phase):
    try:
        yield
    except Seed3Failure:
        raise
    except InvalidStatus as exc:
        status = exc.response.status_code
        raise Seed3Failure(phase, "http_rejected",
                           http_status=status if type(status) is int and 100 <= status <= 599 else None) from None
    except ConnectionClosed as exc:
        code = exc.rcvd.code if exc.rcvd else None
        raise Seed3Failure(phase, "socket_closed",
                           close_code=int(code) if isinstance(code, int) and 1000 <= code <= 4999 else None) from None
    except TimeoutError:
        raise Seed3Failure(phase, "timeout") from None
    except ssl.SSLError:
        raise Seed3Failure(phase, "tls_error") from None
    except socket.gaierror:
        raise Seed3Failure(phase, "dns_error") from None
    except OSError:
        raise Seed3Failure(phase, "network_error") from None
    except WebSocketException:
        raise Seed3Failure(phase, "websocket_protocol_error") from None
    except (TTSError, ValueError, KeyError, TypeError):
        raise Seed3Failure(phase, "protocol_error") from None


@dataclass(frozen=True)
class Provider:
    name: str
    endpoint: str
    model: str
    streaming_input: bool
    streaming_output: bool
    session_reuse: bool
    cancel: str
    input_mode: str
    transport: str
    timeout: float
    parameters: dict = field(default_factory=dict, repr=False)

    @property
    def local(self):
        return self.name == "vllm"


def provider_config(name, catalog, local_url, model, *, env):
    entry = catalog.get(name)
    if name not in ADAPTERS or not isinstance(entry, dict):
        raise ValueError("Unknown TTS provider")
    if (not isinstance(model, str) or not model.strip() or len(model) > 128
            or any(ord(ch) < 32 for ch in model)):
        raise ValueError("Invalid TTS model")
    properties = {key: entry[key] for key in ("endpoint","streaming_input","streaming_output",
        "session_reuse","cancel","input_mode","transport","timeout")}
    model_entry = voice_profile(name, model, catalog=catalog)
    properties.update({key: model_entry[key] for key in ("streaming_input", "input_mode") if key in model_entry})
    profile = Provider(name=name, model=model, **properties)
    # Endpoints and credentials come from the Console provider configuration.
    endpoint = profile.endpoint
    if profile.local:
        endpoint = local_url.rstrip("/") + endpoint
        if profile.transport == "websocket":
            endpoint = endpoint.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
    else:
        endpoint = env.get("OMNI_TTS_API_ENDPOINT") or endpoint
    if platforms := model_entry.get("platforms"):
        from .qianwen_api import valid_audio_endpoint
        # The legacy adapter default must never receive another platform's key.
        if not valid_audio_endpoint(env.get("OMNI_TTS_API_ENDPOINT"), platforms):
            raise ValueError("Explicit Qwen Audio Beijing endpoint required")
    parts = urlsplit(endpoint)
    schemes = {"http", "https"} if profile.transport == "http" else {"ws", "wss"}
    if not profile.local:
        schemes.discard("http")
        schemes.discard("ws")
    if (parts.scheme not in schemes
            or not parts.hostname or parts.username is not None or parts.query or parts.fragment
            or any(ch.isspace() for ch in endpoint)):
        raise ValueError("Invalid TTS endpoint")
    if entry.get("require_listed_runtime_model") and not model_entry:
        raise ValueError("Select a declared model for this TTS adapter")
    if name == "volcengine_seed3" and env.get("OMNI_TTS_API_APP_ID"):
        raise ValueError("Seed TTS 3.0 requires the current model and API Key authentication")
    if not profile.local:
        required = ("APP_ID", "KEY", "SECRET") if name == "xfyun_clone" else ("KEY",)
        for key in required:
            setting = "OMNI_TTS_API_" + key
            value = env.get(setting, "")
            if not value or any(not 32 <= ord(ch) <= 126 for ch in value):
                raise ValueError("Missing or invalid " + setting)
    return replace(profile, endpoint=endpoint)


def settings_from_config(env):
    catalog = provider_catalog()
    name = env.get("OMNI_TTS_API_PROVIDER", "")
    model = env.get("OMNI_TTS_API_MODEL", "")
    base = env.get("OMNI_TTS_API_BASE_URL", "")
    profile = provider_config(name, catalog, base, model, env=env)
    voice = env.get("OMNI_TTS_API_VOICE", "").strip() or voice_profile(
        name, model, catalog=catalog).get("default_voice", "")
    if not voice or len(voice) > 128 or any(ord(ch) < 32 for ch in voice):
        raise ValueError("Set OMNI_TTS_API_VOICE to a valid voice ID")
    rules = parameter_rules(name, model, voice, catalog=catalog)
    overrides = {}
    if "language" in rules and (language := env.get("OMNI_TTS_API_LANGUAGE")):
        if name in {"qwen_audio", "cosyvoice", "volcengine"}:
            language = {"Chinese": "zh-cn" if name == "volcengine" else "zh",
                        "English": "en", "Japanese": "ja", "Korean": "ko",
                        "French": "fr", "Russian": "ru"}.get(language, language)
        if language != "Auto" or "Auto" in rules["language"]["options"]:
            overrides["language"] = language
    if "instructions" in rules and (instruct := env.get("OMNI_TTS_API_INSTRUCTIONS")):
        overrides["instructions"] = instruct
    try:
        configured = json.loads(env.get("OMNI_TTS_API_PARAMETERS") or "{}")
    except ValueError:
        raise ValueError("OMNI_TTS_API_PARAMETERS must be a JSON object") from None
    if not isinstance(configured, dict):
        raise ValueError("OMNI_TTS_API_PARAMETERS must be a JSON object")
    values = resolve_parameters(name, model, voice, {**overrides, **configured}, catalog=catalog)
    profile = replace(profile, parameters=values)
    language, instruct = values.get("language"), values.get("instructions", "")
    default_mode = "complete" if not profile.streaming_input else "sentence" if name == "minimax" else "delta"
    mode = env.get("OMNI_TTS_API_INPUT_MODE") or default_mode
    if mode not in {"delta", "sentence", "complete"} or (not profile.streaming_input and mode != "complete"):
        raise ValueError("Invalid API TTS input mode")
    if any(env.get("OMNI_TTS_API_FALLBACK_" + key) for key in ("BASE_URL", "MODEL", "VOICE")):
        raise ValueError("HTTP TTS fallback has been retired; select a supported TTS route")
    return profile, voice, language, instruct, mode, None


def provider_fields(profile, voice, keys):
    rules = parameter_rules(profile.name, profile.model, voice)
    return {rules[key].get("field", key): value for key in keys
            if key in rules and (value := profile.parameters.get(key)) is not None}


def b64(data):
    return base64.b64encode(data).decode("ascii")


class TTSTiming:
    """One bounded diagnostic per worker request; not the public stage timings."""

    def __init__(self):
        self.started = monotonic()
        self.ref = "provider_" + uuid4().hex[:16]
        self.points = dict.fromkeys(otel_logs.TTS_TIMING_FIELDS)
        self.connection_id = None
        self.reused = None
        self.cache_hit = None
        self.preconnected = None

    def mark(self, name):
        if self.points[name] is None:
            self.points[name] = round((monotonic() - self.started) * 1000)

    def resolver(self, values):
        # Untrusted private response: accept only bounded numeric durations.
        if type(values) is dict:
            for key in ("resolver_queue_ms", "resolver_available_ms", "resolver_choice_ms",
                        "resolver_config_ms", "resolver_lookup_ms", "resolver_server_input_ms",
                        "resolver_server_return_ms", "resolver_server_encode_ms", "resolver_server_handler_ms"):
                value = values.get(key)
                if type(value) is int and 0 <= value <= 86_400_000:
                    self.points[key] = value


class WebSocketTTS:
    def __init__(self, profile, voice, language, instruct, connection, *, env, managed=False, reuse_meta=None,
                 retire_idle=None, **_):
        self.profile = profile
        self.voice, self.language, self.instruct = voice, language, instruct
        self.connection = connection
        self.env = env
        self.ws = None
        self._otel = None
        self._timing = None
        self.reused = False
        self.preconnected_mode = None
        self.managed = managed
        self.reuse_meta = {} if reuse_meta is None else reuse_meta
        self.retire_idle = retire_idle
        self.reuse_enabled = profile.session_reuse
        if profile.name in {"vllm", "volcengine_seed3"} and not managed:
            self.reuse_enabled = False

    def mark(self, phase):
        if self._timing is not None:
            self._timing.mark(phase)

    async def text_wire(self, send, *args, **kwargs):
        self.mark("wire_text_start_ms")
        await send(*args, **kwargs)
        self.mark("wire_text_sent_ms")

    async def init_wire(self, send, *args, **kwargs):
        self.mark("provider_init_start_ms")
        await send(*args, **kwargs)
        self.mark("provider_init_sent_ms")

    async def discard_idle(self, ws, reason):
        # No synthesis has been sent on this rejected checkout. Detach
        # before any await; the worker's bounded retirement owns it.
        if self.retire_idle is not None:
            if self.ws is ws:
                self.ws = None
            self.retire_idle(ws, reason, self.reuse_meta)
        else:
            # Preserve cancellation ownership outside the managed Worker.
            self.ws = ws
            await ws.close()
            self.ws = None

    async def open(self, endpoint=None, headers=None):
        self.preconnected_mode = None
        if self.reuse_enabled or self.reuse_meta.get("preconnected") is True:
            ws = self.connection.pop(self.profile.name, None)
            if ws is not None and ws.state is State.OPEN and self.reuse_meta.get("preconnected") is True:
                # READY-only sockets have never accepted text. An unsolicited
                # frame or remote close before first use is not a valid
                # synthesis prefix; discard it and connect on demand before
                # sending any real text. websockets recv cancellation is safe.
                self.ws = ws  # cancellation now belongs to adapter.cancel()
                try:
                    await asyncio.wait_for(ws.recv(), timeout=.001)
                except TimeoutError:
                    pass
                except (WebSocketException, OSError):
                    await self.discard_idle(ws, "stale_preconnect")
                    ws = None
                else:
                    await self.discard_idle(ws, "stale_preconnect")
                    ws = None
                if ws is None:
                    logging.getLogger("uvicorn.error").info(
                        "API TTS preconnect provider=%s outcome=stale_frame", self.profile.name)
            if ws is not None and ws.state is State.OPEN:
                self.ws = ws
                self.reused = True
                preconnected = self.reuse_meta.pop("preconnected", False) is True
                self.preconnected_mode = self.reuse_meta.pop("preconnected_mode", None) if preconnected else None
                self.reuse_meta.pop("preconnected_at", None)
                if self._timing is not None:
                    self._timing.preconnected = preconnected
                    self._timing.reused = True
                    self._timing.connection_id = self.reuse_meta.get("connection_id")
                if self._otel is not None:
                    self._otel.connection_id = self.reuse_meta.get("connection_id")
                    self._otel.emit("provider.connection.reused", reused=True)
                return True
            if ws is not None:
                await self.discard_idle(ws, "remote_closed")
                if self.retire_idle is None:
                    previous = self.reuse_meta.get("observation")
                    if previous is not None:
                        previous.emit("provider.connection.closed", phase="retired")
        self.reuse_meta.clear()
        self.reused = False
        # Seed3 keeps the actual upgrade request ID. Other adapters use a
        # synthetic local socket correlation ID, not an upstream support ID.
        connection_id = support_id((headers or {}).get("X-Request-Id")) if self.profile.name == "volcengine_seed3" else uuid4().hex
        if self._timing is not None:
            self._timing.reused = False
            self._timing.preconnected = False
        self.mark("ws_open_start_ms")
        try:
            connector = connect
            if voice_profile(self.profile.name, self.profile.model).get("platforms"):
                from .qianwen_api import AudioConnect
                connector = AudioConnect
            self.ws = await connector(endpoint or self.profile.endpoint, additional_headers=headers,
                                      open_timeout=10, close_timeout=1, max_size=2**20, max_queue=4,
                                      proxy=None, ping_interval=None if self.reuse_enabled else 20)
        except Exception as exc:
            if self._otel is not None:
                status = exc.response.status_code if isinstance(exc, InvalidStatus) else None
                if status is not None:
                    self._otel.connection_id = connection_id
                self._otel.emit("provider.connection.failed", phase="handshake", error_code=type(exc).__name__,
                                http_status=status, error_type=type(exc).__name__, message=type(exc).__name__)
            raise
        self.mark("ws_open_end_ms")
        if self._timing is not None:
            self._timing.connection_id = connection_id
        if connection_id is not None:
            self.reuse_meta["connection_id"] = connection_id
        if self._otel is not None:
            self._otel.connection_id = connection_id
            self._otel.emit("provider.connection.opened", reused=False)
        return False

    def bearer(self):
        return {"Authorization": "Bearer " + self.env["OMNI_TTS_API_KEY"]}

    async def send(self, **event):
        await self.ws.send(json.dumps(event, ensure_ascii=False))

    async def recv(self):
        return await asyncio.wait_for(self.ws.recv(), timeout=min(30, self.profile.timeout))

    @staticmethod
    def json(message):
        if not isinstance(message, str):
            raise TTSError("Unexpected binary TTS message")
        event = json.loads(message)
        if not isinstance(event, dict):
            raise TTSError("Invalid TTS event")
        return event

    async def started(self, expected):
        event, audio = await self.read_event()
        if event != expected or audio:
            raise TTSError("TTS provider did not acknowledge session start")

    async def receive_audio(self):
        while True:
            event, audio = await self.read_event()
            if audio:
                yield audio
            if event == self.done:
                return

    @staticmethod
    async def close_idle(ws):
        await ws.close()

    async def preconnect_transport(self):
        """Adapter override separates connection handshake from synthesis task."""
        raise NotImplementedError

    def detach_preconnected(self):
        if self.ws is not None and self.ws.state is State.OPEN and not self.connection:
            self.connection[self.profile.name], self.ws = self.ws, None

    async def release(self):
        if self.reuse_enabled and self.ws is not None and self.ws.state is State.OPEN and self.profile.name not in self.connection:
            self.reuse_meta["close"] = type(self).close_idle
            self.reuse_meta["observation"] = self._otel
            self.connection[self.profile.name], self.ws = self.ws, None
        else:
            await self.cancel()

    async def cancel(self):
        if self.ws is not None:
            ws, self.ws = self.ws, None
            await ws.close()
            if self._otel is not None:
                self._otel.emit("provider.connection.closed", phase="disconnect")


class VllmTTS(WebSocketTTS):
    done = "session.done"

    async def preconnect_transport(self):
        headers = self.bearer() if self.env.get("OMNI_TTS_API_KEY") else None
        return await self.open(headers=headers)

    async def start(self):
        self.audio_started = False
        self.audio_finished = False
        self.audio_bytes = 0
        self.modern = None
        reused = await self.preconnect_transport()
        self.utterance = self.reuse_meta.get("utterance", 0)
        if not reused or self.preconnected_mode == "transport":
            await self.init_wire(self.send, type="session.config", model=self.profile.model, voice=self.voice.lower(),
                            language=self.language, task_type="CustomVoice", model_input_mode="incremental",
                            text_input_mode="commitment", split_granularity="none", stream_audio=True,
                            response_format="pcm", **({"instructions": self.instruct} if self.instruct else {}))

    async def append_text(self, text):
        await self.text_wire(self.send, type="input.text", text=text)

    async def finish(self):
        await self.send(type="input.done")

    async def read_event(self):
        message = await self.recv()
        if isinstance(message, bytes):
            if not self.audio_started or self.audio_finished:
                raise TTSError("vLLM audio outside audio.start/audio.done")
            self.audio_bytes += len(message)
            return None, message
        event = self.json(message)
        kind = event.get("type")
        if kind == "error" or (kind == "audio.done" and event.get("error")):
            raise tts_failure("vLLM TTS synthesis failed", event.get("code"), event.get("message"), event.get("type"))
        if kind == "audio.start":
            if (self.audio_started or event.get("format") != "pcm"
                    or event.get("sample_rate", RATE) != RATE or event.get("channels", 1) != 1):
                raise TTSError("Expected one incremental vLLM PCM stream")
            self.modern = "utterance_index" in event
            if not self.modern and self.utterance:
                raise TTSError("Missing vLLM utterance identity")
            self.audio_started = True
        if kind in {"audio.start", "audio.done", self.done} and self.modern:
            if type(event.get("utterance_index")) is not int or event["utterance_index"] != self.utterance:
                raise TTSError("Unexpected vLLM utterance")
            if kind != self.done and (type(event.get("sentence_index")) is not int or event["sentence_index"] != 0):
                raise TTSError("Unexpected vLLM sentence")
        if kind == "audio.done":
            if not self.audio_started or self.audio_finished:
                raise TTSError("Unexpected vLLM audio completion")
            if self.modern and (type(event.get("total_bytes")) is not int or event["total_bytes"] != self.audio_bytes):
                raise TTSError("Incomplete incremental vLLM PCM byte count")
            self.audio_finished = True
        if kind == self.done and (not self.audio_started or event.get("total_sentences") != 1
                                  or (self.modern and not self.audio_finished)):
            raise TTSError("Incomplete incremental vLLM TTS stream")
        return kind, None

    async def release(self):
        # Older self-hosted versions without explicit utterance boundaries still
        # work, but cannot safely reuse a connection for a second response.
        if self.modern and self.audio_finished:
            self.reuse_meta["utterance"] = self.utterance + 1
        else:
            self.reuse_enabled = False
        await super().release()

    @staticmethod
    async def close_idle(ws):
        try:
            if ws.state is State.OPEN:
                with suppress(TimeoutError, WebSocketException, OSError):
                    async with asyncio.timeout(0.2):
                        await ws.send(json.dumps({"type": "session.close"}))
        finally:
            await ws.close()


class QwenRealtimeTTS(WebSocketTTS):
    done = "session.finished"

    async def event(self, kind, **fields):
        await self.send(type=kind, event_id=uuid4().hex, **fields)

    async def preconnect_transport(self):
        reused = await self.open(self.profile.endpoint + "?" + urlencode({"model": self.profile.model}),
                                 self.bearer())
        if not reused:
            await self.started("session.created")
            self.mark("provider_connected_ms")
        return reused

    async def start(self):
        await self.preconnect_transport()
        await self.init_wire(self.event, "session.update", session={"voice": self.voice,
                         "mode": "server_commit", "language_type": self.language,
                         "response_format": "pcm", "sample_rate": RATE,
                         **provider_fields(self.profile, self.voice, ("rate", "pitch", "volume"))})
        await self.started("session.updated")
        self.mark("provider_ready_ms")

    async def append_text(self, text):
        await self.text_wire(self.event, "input_text_buffer.append", text=text)

    async def finish(self):
        await self.event("session.finish")

    async def read_event(self):
        event = self.json(await self.recv())
        kind = event.get("type")
        if kind == "error" or (kind == "response.done"
                               and event.get("response", {}).get("status") in {"failed", "cancelled", "incomplete"}):
            detail = event.get("error")
            if not isinstance(detail, dict):
                detail = ((event.get("response") or {}).get("status_details") or {}).get("error")
            raise attach_error_detail(TTSError("Qwen Realtime TTS synthesis failed"), detail)
        return kind, base64.b64decode(event["delta"], validate=True) if kind == "response.audio.delta" else None


class DashScopeDuplexTTS(WebSocketTTS):
    done = "task-finished"

    async def action(self, action, **payload):
        await self.send(header={"action": action, "task_id": self.task_id, "streaming": "duplex"},
                        payload=payload)

    async def preconnect_transport(self):
        return await self.open(headers=self.bearer())

    async def start(self):
        self.task_id = uuid4().hex
        await self.preconnect_transport()
        parameters = provider_fields(self.profile, self.voice, ("rate", "pitch", "volume", "markdown"))
        if self.language:
            parameters["language_hints"] = [self.language]
        if self.instruct:
            parameters["instruction"] = self.instruct
        await self.init_wire(self.action, "run-task", task_group="audio", task="tts", function="SpeechSynthesizer",
                          model=self.profile.model, input={},
                          parameters={"text_type": "PlainText", "voice": self.voice,
                                      "format": "pcm", "sample_rate": RATE, "enable_ssml": False,
                                      **parameters})
        await self.started("task-started")
        self.mark("provider_ready_ms")

    async def append_text(self, text):
        await self.text_wire(self.action, "continue-task", input={"text": text})

    async def finish(self):
        await self.action("finish-task", input={})

    async def read_event(self):
        message = await self.recv()
        if isinstance(message, bytes):
            return None, message
        header = self.json(message)["header"]
        if header.get("task_id") != self.task_id or header.get("event") == "task-failed":
            raise tts_failure("DashScope TTS task failed", header.get("error_code"), header.get("error_message"), header.get("event"))
        return header.get("event"), None


class MiniMaxTTS(WebSocketTTS):
    done = "task_finished"

    async def preconnect_transport(self):
        reused = await self.open(headers=self.bearer())
        if not reused:
            await self.started("connected_success")
            self.mark("provider_connected_ms")
        return reused

    async def start(self):
        self.segment_done = asyncio.Event()
        await self.preconnect_transport()
        voice_settings = provider_fields(self.profile, self.voice, ("rate", "pitch", "volume", "emotion"))
        await self.init_wire(self.send, event="task_start", model=self.profile.model,
                        **provider_fields(self.profile, self.voice, ("language",)),
                        voice_setting={"voice_id": self.voice, **voice_settings},
                        audio_setting={"format": "pcm", "sample_rate": RATE, "channel": 1})
        await self.started("task_started")
        self.mark("provider_ready_ms")

    async def append_text(self, text):
        if not text.strip():
            return
        self.segment_done.clear()
        await self.text_wire(self.send, event="task_continue", text=text)
        await self.segment_done.wait()

    async def finish(self):
        await self.send(event="task_finish")

    async def read_event(self):
        event = self.json(await self.recv())
        kind = event.get("event")
        if kind == "task_failed" or event.get("base_resp", {}).get("status_code", 0):
            error = event.get("base_resp") or {}
            raise tts_failure("MiniMax TTS task failed", error.get("status_code"), error.get("status_msg"), kind)
        if kind == "task_continued" and event.get("is_final") is True:
            self.segment_done.set()
        return kind, bytes.fromhex((event.get("data") or {}).get("audio") or "") if kind == "task_continued" else None


class XfyunCloneTTS(WebSocketTTS):
    done = 2
    languages = ("Chinese", "English", "Japanese", "Korean", "Russian", "French", "Arabic", "Spanish", "Cantonese")
    max_encoded_text = 8000

    async def preconnect_transport(self):
        endpoint = urlsplit(self.profile.endpoint)
        date = formatdate(usegmt=True)
        request = f"host: {endpoint.netloc}\ndate: {date}\nGET {endpoint.path} HTTP/1.1"
        key, secret = self.env["OMNI_TTS_API_KEY"], self.env["OMNI_TTS_API_SECRET"]
        signature = b64(hmac.digest(secret.encode(), request.encode(), "sha256"))
        authorization = f'api_key="{key}", algorithm="hmac-sha256", headers="host date request-line", signature="{signature}"'
        query = urlencode({"host": endpoint.netloc, "date": date, "authorization": b64(authorization.encode())})
        return await self.open(self.profile.endpoint + "?" + query)

    async def start(self):
        self.seq = 0
        self.sid = None
        self.pending = []
        self.pending_bytes = 0
        await self.preconnect_transport()

    async def frame(self, status, text):
        encoded = b64(text.encode("utf-8"))
        if len(encoded) > self.max_encoded_text:
            raise TTSError("Xfyun TTS frame exceeds text limit")
        header = {"app_id": self.env["OMNI_TTS_API_APP_ID"], "status": status, "res_id": self.voice}
        first = {}
        if not self.seq:
            settings = provider_fields(self.profile, self.voice, ("rate", "pitch", "volume", "english_reading",
                                                                  "number_reading"))
            language = parameter_rules(self.profile.name, self.profile.model, self.voice)["language"]["field"]
            first["parameter"] = {"tts": {"vcn": self.profile.model, language: self.languages.index(self.language),
                                         "audio": {"encoding": "raw", "sample_rate": RATE}, **settings}}
        payload = {"text": {"encoding": "utf8", "compress": "raw", "format": "plain", "status": status,
                            "seq": self.seq, "text": encoded}}
        if text:
            await self.text_wire(self.send, header=header, **first, payload=payload)
        else:
            await self.send(header=header, **first, payload=payload)
        self.seq += 1

    async def append_text(self, text):
        if not self.profile.streaming_input:
            size = self.pending_bytes + len(text.encode("utf-8"))
            if size > self.max_encoded_text // 4 * 3:
                raise TTSError("Xfyun TTS frame exceeds text limit")
            self.pending_bytes = size
            self.pending.append(text)
            return
        # At most 1500 Unicode code points fit within the documented 8000 encoded bytes.
        for offset in range(0, len(text), 1500):
            await self.frame(0 if not self.seq else 1, text[offset:offset+1500])

    async def finish(self):
        await self.frame(2, "".join(self.pending))

    async def read_event(self):
        event = self.json(await self.recv())
        header = event["header"]
        sid = header.get("sid")
        if header.get("code") != 0 or not sid or (self.sid is not None and self.sid != sid):
            raise tts_failure("Xfyun TTS session failed", header.get("code"), header.get("message"))
        self.sid = sid
        audio = (event.get("payload") or {}).get("audio") or {}
        if audio.get("audio"):
            if (audio.get("encoding", "raw") != "raw" or audio.get("sample_rate", RATE) != RATE
                    or audio.get("channels", 1) != 1 or audio.get("bit_depth", 16) != 16):
                raise TTSError("Unexpected Xfyun TTS audio format")
            return header.get("status"), base64.b64decode(audio["audio"], validate=True)
        return header.get("status"), None


class VolcengineTTS(WebSocketTTS):
    done = 152
    connection_started = 50
    session_started = 150
    tts_response = 352

    async def frame(self, event, payload=None, *, session=True):
        data = json.dumps(payload or {}, ensure_ascii=False).encode()
        packet = b"\x11\x14\x10\x00" + struct.pack(">I", event)
        if session:
            packet += struct.pack(">I", len(self.session_id)) + self.session_id
        await self.ws.send(packet + struct.pack(">I", len(data)) + data)

    async def preconnect_transport(self):
        self.active = False
        if not hasattr(self, "session_id"):
            self.session_id = b""
        key, app_id = self.env["OMNI_TTS_API_KEY"], self.env.get("OMNI_TTS_API_APP_ID")
        auth = {"X-Api-App-Id": app_id, "X-Api-Access-Key": key} if app_id else {"X-Api-Key": key}
        reused = await self.open(headers={**auth, "X-Api-Resource-Id": self.profile.model,
                                         "X-Api-Connect-Id": uuid4().hex})
        if not reused:
            await self.frame(1, session=False)
            await self.started(self.connection_started)
            self.mark("provider_connected_ms")
        return reused

    async def start(self):
        self.session_id = uuid4().hex.encode()
        await self.preconnect_transport()
        audio = provider_fields(self.profile, self.voice, ("rate", "volume"))
        request = {"speaker": self.voice, "audio_params": {"format": "pcm", "sample_rate": RATE, **audio}}
        additions = provider_fields(self.profile, self.voice, ("language", "dialect"))
        pitch = self.profile.parameters.get("pitch")
        if pitch is not None:
            additions["post_process"] = {"pitch": pitch}
        if self.instruct:
            additions["context_texts"] = [self.instruct]
        if additions:
            request["additions"] = json.dumps(additions, ensure_ascii=False)
        await self.init_wire(self.frame, 100, {"event": 100, "namespace": "BidirectionalTTS",
                               "user": {"uid": self.session_id.decode()}, "req_params": request})
        await self.started(self.session_started)
        self.mark("provider_ready_ms")
        self.active = True

    async def append_text(self, text):
        await self.text_wire(self.frame, 200, {"event": 200, "namespace": "BidirectionalTTS", "req_params": {"text": text}})

    async def finish(self):
        await self.frame(102)
        self.active = False

    async def cancel(self):
        try:
            if self.ws is not None and self.active:
                with suppress(TimeoutError, WebSocketException, OSError):
                    async with asyncio.timeout(0.2):
                        await self.frame(101)
        finally:
            await super().cancel()

    async def read_event(self):
        data = await self.recv()
        if not isinstance(data, bytes) or len(data) < 16 or data[0] != 0x11 or data[3]:
            raise TTSError("Invalid Volcengine TTS packet")
        kind, flags = data[1] >> 4, data[1] & 15
        if kind not in {9, 11} or flags != 4 or data[2] not in {0x00, 0x10}:
            raise TTSError("Volcengine TTS request failed")
        event, id_size = struct.unpack_from(">II", data, 4)
        offset = 12 + id_size
        if offset + 4 > len(data):
            raise TTSError("Truncated Volcengine TTS packet")
        if event not in {50, 51, 52} and data[12:offset] != self.session_id:
            raise TTSError("Unexpected Volcengine TTS session")
        size = struct.unpack_from(">I", data, offset)[0]
        payload = data[offset+4:]
        if len(payload) != size or event in {51, 151, 153}:
            raise tts_failure("Volcengine TTS session failed", event)
        return event, payload if kind == 11 and event == self.tts_response else None


    @staticmethod
    async def close_idle(ws):
        try:
            if ws.state is State.OPEN:
                with suppress(TimeoutError, WebSocketException, OSError):
                    async with asyncio.timeout(0.2):
                        data = b"{}"
                        await ws.send(b"\x11\x14\x10\x00" + struct.pack(">II", 2, len(data)) + data)
                        await ws.recv()  # bounded ConnectionFinished handshake
        finally:
            await ws.close()


class VolcengineSeed3TTS(WebSocketTTS):
    """Serial flush batches for an unchanged authenticated Realtime session."""
    done = "closed"

    def _elapsed_ms(self):
        return round((monotonic() - self._otel.started) * 1000)

    async def start(self):
        # One bounded summary per attempt, including pooled sockets.
        self.protocol = {"text_chunks": 0, "text_chars": 0, "audio_bytes": 0}
        endpoint = self.profile.endpoint.rstrip("/") + "/" + quote(self.voice, safe="") + "/streaming-input"
        self.done = "flushed" if self.reuse_enabled else "closed"
        self.reused = False
        self.ready = self.final_requested = False
        with seed3_guard("handshake"):
            self.reused = await self.open(endpoint=endpoint, headers={"X-Api-Key": self.env["OMNI_TTS_API_KEY"],
                                                                       "X-Request-Id": str(uuid4())})
        if self.reused:
            self.ready = True
            return
        with seed3_guard("init"):
            voice_settings = provider_fields(self.profile, self.voice, ("rate", "volume", "pitch"))
            if self.instruct:
                voice_settings["instructions"] = [self.instruct]
            await self.init_wire(self.send, event="init", model_id=self.profile.model,
                            output_format={"format": "pcm", "sample_rate": RATE},
                            voice_settings=voice_settings)
        with seed3_guard("ready"):
            await self.started("ready")
        self.mark("provider_ready_ms")
        self.ready = True

    async def append_text(self, text):
        if text:
            with seed3_guard("text"):
                await self.text_wire(self.send, event="text", content=text)
            if self._otel:
                self.protocol["text_chunks"] += 1
                self.protocol["text_chars"] += len(text)
                self.protocol["last_text_ms"] = self._elapsed_ms()
                self.protocol.setdefault("first_text_ms", self.protocol["last_text_ms"])

    async def finish(self):
        self.final_requested = True
        command = "flush" if self.reuse_enabled else "close"
        if self._otel:
            self.protocol.update(end_command=command, end_start_ms=self._elapsed_ms())
        with seed3_guard(command):
            await self.send(event=command)
        if self._otel:
            self.protocol["end_sent_ms"] = self._elapsed_ms()

    async def read_event(self):
        # On receipt this is the state of the duplex client, not a claim about
        # when the server first encountered the error.
        phase = "ready" if not self.ready else ("await_final" if self.final_requested else "receive")
        with seed3_guard(phase):
            event = self.json(await self.recv())
        # The sender may have flushed while recv() was suspended.
        phase = "ready" if not self.ready else ("await_final" if self.final_requested else "receive")
        kind = event.get("event")
        if not isinstance(kind, str):
            raise Seed3Failure(phase, "unknown_event")
        terminal = "error" if kind == "error" else None
        if kind == "final":
            reason = event.get("reason")
            terminal = "invalid_final"
            if event.get("is_final") is True:
                if reason == "TTS_STREAM_FINAL_REASON_FLUSHED":
                    terminal = "flushed"
                elif reason == "TTS_STREAM_FINAL_REASON_CLOSED":
                    terminal = "closed"
        if self._otel and terminal:
            # The receive task may run while send() is suspended, even in the same ms.
            end_state = ("sent" if "end_sent_ms" in self.protocol else
                         "sending" if "end_start_ms" in self.protocol else "not_started")
            self.protocol.update(terminal=terminal, terminal_ms=self._elapsed_ms(),
                                 end_state_at_terminal=end_state)
        if kind == "error":
            detail = event.get("error")
            raise Seed3Failure(phase, "upstream_rejected", error=detail if isinstance(detail, dict) else {})
        if kind == "audio":
            audio = event.get("audio")
            if not isinstance(audio, str):
                raise Seed3Failure(phase, "invalid_audio")
            try:
                chunk = base64.b64decode(audio, validate=True)
            except ValueError:
                raise Seed3Failure(phase, "invalid_audio") from None
            if chunk and self._otel:
                self.protocol["audio_bytes"] += len(chunk)
                self.protocol["last_audio_ms"] = self._elapsed_ms()
                self.protocol.setdefault("first_audio_ms", self.protocol["last_audio_ms"])
            return kind, chunk
        if kind == "final":
            if event.get("is_final") is not True:
                raise Seed3Failure(phase, "invalid_final")
            if terminal == self.done:
                return self.done, None
            # A CLOSED event is not a reusable FLUSHED boundary.
            raise Seed3Failure(phase, "unexpected_closed" if terminal == "closed"
                               else "unexpected_flushed" if terminal == "flushed"
                               else "unexpected_final_reason")
        elif kind not in {"ready", "alignment"}:
            raise Seed3Failure(phase, "unknown_event")
        return kind, None


    @staticmethod
    async def close_idle(ws):
        try:
            if ws.state is State.OPEN:
                with suppress(TimeoutError, WebSocketException, OSError, TTSError, ValueError):
                    async with asyncio.timeout(0.2):
                        await ws.send(json.dumps({"event": "close"}))
                        while True:
                            frame = WebSocketTTS.json(await ws.recv())
                            if frame.get("event") in {"final", "error"}:
                                break
        finally:
            await ws.close()


ADAPTERS = {"vllm": VllmTTS,
            "qwen_realtime": QwenRealtimeTTS, "qwen_audio": DashScopeDuplexTTS,
            "cosyvoice": DashScopeDuplexTTS, "minimax": MiniMaxTTS, "xfyun_clone": XfyunCloneTTS,
            "volcengine": VolcengineTTS, "volcengine_seed3": VolcengineSeed3TTS}


class ResponseTTS:
    """Feed one response, with bounded backpressure and replay before the first PCM only."""

    def __init__(self, primary, fallback=None, *, timing=None):
        self.primary, self.fallback = primary, fallback
        self.timing = timing
        self.queue = asyncio.Queue(maxsize=8)
        self.text_size = 0
        self.speech = SpeechText()

    def start(self, *, audio, metric):
        self.worker = asyncio.create_task(self.run(audio, metric))

    async def append_text(self, text):
        self.text_size += len(text)
        if self.text_size > MAX_TEXT:
            raise TTSError("TTS response exceeds text limit")
        if spoken := self.speech.feed(text):
            await self.put(spoken)

    async def send_eof(self):
        if tail := self.speech.feed("", final=True):
            await self.put(tail)
        await self.put(None)

    async def put(self, item):
        if self.worker.done():
            await self.worker
            raise TTSError("TTS completed before text input")
        if not self.queue.full():
            self.queue.put_nowait(item)
            return
        put = asyncio.create_task(self.queue.put(item))
        try:
            await asyncio.wait((self.worker, put), return_when=asyncio.FIRST_COMPLETED)
            if self.worker.done() and (item is not None or not put.done()):
                await self.worker
                raise TTSError("TTS completed before text input")
        finally:
            put.cancel()
            await asyncio.gather(put, return_exceptions=True)

    async def cancel(self):
        self.worker.cancel()
        await asyncio.gather(self.worker, return_exceptions=True)

    async def run(self, audio, metric):
        replay = []
        consumed_eof = False
        played = False
        first = ""
        while not first.strip():
            part = await self.queue.get()
            if part is None:
                return
            first += part

        if self.timing is not None:
            self.timing.mark("first_effective_text_ms")

        async def attempt(adapter, pending, eof, save):
            nonlocal consumed_eof, played
            finishing = False
            first_text = True
            ok = False
            tail = b""
            total = 0
            env = getattr(adapter, "env", {})
            telemetry = ProviderObservation("tts", adapter.profile, "websocket",
                                            credentials=(env.get(key) for key in ("OMNI_TTS_API_KEY", "OMNI_TTS_API_SECRET", "OMNI_TTS_API_APP_ID")),
                                            private_inputs=(getattr(adapter, "instruct", None),))
            adapter._otel = telemetry
            # Worker uses only the primary route; preserve independent telemetry
            # on any standalone fallback attempt.
            timing = self.timing if adapter is self.primary else None
            if timing is not None:
                telemetry.ref = timing.ref
                adapter._timing = timing
            telemetry.start()
            outcome = "cancelled"

            async def feed():
                nonlocal finishing, first_text, consumed_eof

                async def submit(text):
                    nonlocal first_text
                    if save and not played:
                        replay.append(text)
                    if first_text:
                        await metric("tts_first_text", chars=len(text))
                        first_text = False
                    if len(text) >= 4:
                        telemetry.protect_input(text)
                    if timing is not None:
                        timing.mark("append_start_ms")
                    await adapter.append_text(text)
                    if timing is not None:
                        timing.mark("append_end_ms")

                for text in pending:
                    await submit(text)
                if not eof:
                    while (text := await self.queue.get()) is not None:
                        await submit(text)
                consumed_eof = finishing = True
                await adapter.finish()

            async def receive():
                nonlocal tail, total, played
                async for message in adapter.receive_audio():
                    pcm = tail + message
                    end = len(pcm) & ~1
                    tail = pcm[end:]
                    if end:
                        if not played:
                            # Commit before attempting delivery. The client may have
                            # received a frame even if the send later fails.
                            played = True
                            replay.clear()
                            if timing is not None:
                                timing.mark("first_pcm_ms")
                            await metric("tts_first_audio")
                            telemetry.result("audio_first", audio_bytes=end)
                        await audio(pcm[:end])
                        total += end
                        telemetry.audio_progress(total)
                if not finishing or tail or not total:
                    if isinstance(adapter, VolcengineSeed3TTS):
                        raise Seed3Failure("await_final", "premature_final" if not finishing
                                           else "incomplete_pcm" if tail else "no_audio")
                    raise TTSError("Incomplete TTS PCM stream")

            sender = receiver = None
            try:
                async with asyncio.timeout(adapter.profile.timeout):
                    if timing is not None:
                        timing.mark("adapter_start_ms")
                    await adapter.start()
                    if timing is not None:
                        timing.mark("adapter_ready_ms")
                    sender = asyncio.create_task(feed())
                    receiver = asyncio.create_task(receive())
                    await asyncio.gather(sender, receiver)
                    ok = True
                    outcome = "success"
                    telemetry.result("audio_final", audio_bytes=total)
            except Exception as exc:
                outcome = "timeout" if isinstance(exc, TimeoutError) or getattr(exc, "kind", None) == "timeout" else "failed"
                telemetry.exception(exc, phase="synthesis", outcome=outcome)
                raise
            finally:
                tasks = [task for task in (sender, receiver) if task is not None]
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                try:
                    if ok:
                        await adapter.release()
                    else:
                        await adapter.cancel()
                finally:
                    telemetry.finish(outcome, reused=getattr(adapter, "reused", None),
                                     protocol=getattr(adapter, "protocol", None))

        transport_errors = (TTSError, WebSocketException, httpx.HTTPError, OSError, ValueError, KeyError, TypeError)
        try:
            await attempt(self.primary, [first], False, self.fallback is not None)
        except transport_errors as exc:
            if played or self.fallback is None:
                if isinstance(exc, Seed3Failure):
                    raise
                if isinstance(self.primary, VolcengineSeed3TTS) and isinstance(exc, TimeoutError):
                    raise Seed3Failure("synthesis", "timeout") from None
                raise TTSError("TTS synthesis failed") from None
            await metric("tts_fallback")
            try:
                await attempt(self.fallback, replay or [first], consumed_eof, False)
            except transport_errors:
                raise TTSError("TTS fallback failed") from None
        await metric("tts_segment")
