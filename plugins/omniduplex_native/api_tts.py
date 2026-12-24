"""Response-scoped provider transports for the native Cascade TTS worker."""

import asyncio
import base64
from contextlib import suppress
from dataclasses import dataclass, field, replace
from email.utils import formatdate
import hmac
import json
import struct
from urllib.parse import quote, urlencode, urlsplit
from uuid import uuid4

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException
from websockets.protocol import State

from omniduplex_native.api_tts_profile import (
    MAX_TEXT, RATE, parameter_rules, provider_catalog, resolve_parameters, voice_profile,
)


class TTSError(RuntimeError):
    """Provider failures that can be reported without exposing credentials."""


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
        return self.name in {"vllm", "vllm_http"}


def provider_config(name, catalog, local_url, model, *, env):
    entry = catalog.get(name)
    if name not in ADAPTERS or not isinstance(entry, dict):
        raise ValueError("Unknown TTS provider")
    if (not isinstance(model, str) or not model.strip() or len(model) > 128
            or any(ord(ch) < 32 for ch in model)):
        raise ValueError("Invalid TTS model")
    properties = {key: value for key, value in entry.items() if key not in {"models", "parameters"}}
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
    parts = urlsplit(endpoint)
    schemes = {"http", "https"} if profile.transport == "http" else {"ws", "wss"}
    if not profile.local:
        schemes.discard("http")
        schemes.discard("ws")
    if (parts.scheme not in schemes
            or not parts.hostname or parts.username is not None or parts.query or parts.fragment
            or any(ch.isspace() for ch in endpoint)):
        raise ValueError("Invalid TTS endpoint")
    if name == "xfyun_clone" and model not in {"x5_clone", "x6_clone"}:
        raise ValueError("Select the Xfyun clone version using tts.model")
    if name == "volcengine" and model != "seed-icl-2.0":
        raise ValueError("Select the supported Volcengine clone resource")
    if name == "volcengine_seed3" and (model != "doubao-seed-tts-3.0" or env.get("OMNI_TTS_API_APP_ID")):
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
    fallback_base = env.get("OMNI_TTS_API_FALLBACK_BASE_URL", "")
    fallback = None
    if fallback_base:
        fallback_model = env.get("OMNI_TTS_API_FALLBACK_MODEL", "")
        fallback_voice = env.get("OMNI_TTS_API_FALLBACK_VOICE", "").strip() or voice_profile(
            "vllm_http", fallback_model, catalog=catalog).get("default_voice", "")
        if not fallback_voice or len(fallback_voice) > 128:
            raise ValueError("Invalid API TTS fallback voice")
        alternate = provider_config("vllm_http", catalog, fallback_base, fallback_model, env=env)
        fallback = (replace(alternate, parameters=resolve_parameters("vllm_http", fallback_model,
                                                                    fallback_voice, {}, catalog=catalog)),
                    fallback_voice)
    return profile, voice, language, instruct, mode, fallback


def provider_fields(profile, voice, keys):
    rules = parameter_rules(profile.name, profile.model, voice)
    return {rules[key].get("field", key): value for key in keys
            if key in rules and (value := profile.parameters.get(key)) is not None}


def b64(data):
    return base64.b64encode(data).decode("ascii")


class WebSocketTTS:
    def __init__(self, profile, voice, language, instruct, connection, *, env, **_):
        self.profile = profile
        self.voice, self.language, self.instruct = voice, language, instruct
        self.connection = connection
        self.env = env
        self.ws = None

    async def open(self, endpoint=None, headers=None):
        if self.profile.session_reuse:
            ws = self.connection.pop(self.profile.name, None)
            if ws is not None and ws.state is State.OPEN:
                self.ws = ws
                return True
        self.ws = await connect(endpoint or self.profile.endpoint, additional_headers=headers,
                                open_timeout=10, close_timeout=1, max_size=2**20, max_queue=4,
                                proxy=None)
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

    async def release(self):
        if self.profile.session_reuse and self.ws.state is State.OPEN and self.profile.name not in self.connection:
            self.connection[self.profile.name], self.ws = self.ws, None
        else:
            await self.cancel()

    async def cancel(self):
        if self.ws is not None:
            ws, self.ws = self.ws, None
            await ws.close()


class VllmTTS(WebSocketTTS):
    done = "session.done"

    async def start(self):
        self.audio_started = False
        headers = self.bearer() if self.env.get("OMNI_TTS_API_KEY") else None
        await self.open(headers=headers)
        await self.send(type="session.config", model=self.profile.model, voice=self.voice.lower(),
                        language=self.language, task_type="CustomVoice", model_input_mode="incremental",
                        text_input_mode="commitment", split_granularity="none", stream_audio=True,
                        response_format="pcm", **({"instructions": self.instruct} if self.instruct else {}))

    async def append_text(self, text):
        await self.send(type="input.text", text=text)

    async def finish(self):
        await self.send(type="input.done")

    async def read_event(self):
        message = await self.recv()
        if isinstance(message, bytes):
            if not self.audio_started:
                raise TTSError("vLLM audio arrived before audio.start")
            return None, message
        event = self.json(message)
        kind = event.get("type")
        if kind == "error" or (kind == "audio.done" and event.get("error")):
            raise TTSError("vLLM TTS synthesis failed")
        if kind == "audio.start":
            if (self.audio_started or event.get("format") != "pcm"
                    or event.get("sample_rate", RATE) != RATE or event.get("channels", 1) != 1):
                raise TTSError("Expected one incremental vLLM PCM stream")
            self.audio_started = True
        if kind == self.done and (not self.audio_started or event.get("total_sentences") != 1):
            raise TTSError("Incomplete incremental vLLM TTS stream")
        return kind, None


class CompleteSpeechTTS:
    def __init__(self, profile, voice, language, instruct, _, *, http, env):
        self.profile, self.http = profile, http
        key = env.get("OMNI_TTS_API_KEY")
        self.headers = {"Authorization": "Bearer " + key} if key else {}
        self.body = {"model": profile.model, "voice": voice, "response_format": "pcm",
                     "stream_format": "audio",
                     **({"instructions": instruct} if instruct else {})}
        if profile.local:
            self.body.update(voice=voice.lower(), language=language, task_type="CustomVoice", sample_rate=RATE)
        else:
            self.body.update(provider_fields(profile, voice, ("rate",)))
        self.text = []
        self.ready = asyncio.Event()

    async def start(self):
        pass

    async def append_text(self, text):
        self.text.append(text)

    async def finish(self):
        self.ready.set()

    async def receive_audio(self):
        await self.ready.wait()
        async with self.http.stream("POST", self.profile.endpoint,
                                    json={**self.body, "input": "".join(self.text)},
                                    headers=self.headers, follow_redirects=False) as response:
            response.raise_for_status()
            if response.headers.get("content-type", "").split(";")[0] not in {
                    "audio/pcm", "audio/raw", "application/octet-stream"}:
                raise TTSError("Unexpected vLLM speech response format")
            async for chunk in response.aiter_bytes():
                yield chunk

    async def cancel(self):
        # The receive task owns the HTTP response context.
        pass

    release = cancel


class QwenRealtimeTTS(WebSocketTTS):
    done = "session.finished"

    async def event(self, kind, **fields):
        await self.send(type=kind, event_id=uuid4().hex, **fields)

    async def start(self):
        await self.open(self.profile.endpoint + "?" + urlencode({"model": self.profile.model}),
                        self.bearer())
        await self.started("session.created")
        await self.event("session.update", session={"voice": self.voice,
                         "mode": "server_commit", "language_type": self.language,
                         "response_format": "pcm", "sample_rate": RATE,
                         **provider_fields(self.profile, self.voice, ("rate", "pitch", "volume"))})
        await self.started("session.updated")

    async def append_text(self, text):
        await self.event("input_text_buffer.append", text=text)

    async def finish(self):
        await self.event("session.finish")

    async def read_event(self):
        event = self.json(await self.recv())
        kind = event.get("type")
        if kind == "error" or (kind == "response.done"
                               and event.get("response", {}).get("status") in {"failed", "cancelled", "incomplete"}):
            raise TTSError("Qwen Realtime TTS synthesis failed")
        return kind, base64.b64decode(event["delta"], validate=True) if kind == "response.audio.delta" else None


class DashScopeDuplexTTS(WebSocketTTS):
    done = "task-finished"

    async def action(self, action, **payload):
        await self.send(header={"action": action, "task_id": self.task_id, "streaming": "duplex"},
                        payload=payload)

    async def start(self):
        self.task_id = uuid4().hex
        await self.open(headers=self.bearer())
        parameters = provider_fields(self.profile, self.voice, ("rate", "pitch", "volume", "markdown"))
        if self.language:
            parameters["language_hints"] = [self.language]
        if self.instruct:
            parameters["instruction"] = self.instruct
        await self.action("run-task", task_group="audio", task="tts", function="SpeechSynthesizer",
                          model=self.profile.model, input={},
                          parameters={"text_type": "PlainText", "voice": self.voice,
                                      "format": "pcm", "sample_rate": RATE, "enable_ssml": False,
                                      **parameters})
        await self.started("task-started")

    async def append_text(self, text):
        await self.action("continue-task", input={"text": text})

    async def finish(self):
        await self.action("finish-task", input={})

    async def read_event(self):
        message = await self.recv()
        if isinstance(message, bytes):
            return None, message
        header = self.json(message)["header"]
        if header.get("task_id") != self.task_id or header.get("event") == "task-failed":
            raise TTSError("DashScope TTS task failed")
        return header.get("event"), None


class MiniMaxTTS(WebSocketTTS):
    done = "task_finished"

    async def start(self):
        self.segment_done = asyncio.Event()
        await self.open(headers=self.bearer())
        await self.started("connected_success")
        voice_settings = provider_fields(self.profile, self.voice, ("rate", "pitch", "volume", "emotion"))
        await self.send(event="task_start", model=self.profile.model,
                        **provider_fields(self.profile, self.voice, ("language",)),
                        voice_setting={"voice_id": self.voice, **voice_settings},
                        audio_setting={"format": "pcm", "sample_rate": RATE, "channel": 1})
        await self.started("task_started")

    async def append_text(self, text):
        if not text.strip():
            return
        self.segment_done.clear()
        await self.send(event="task_continue", text=text)
        await self.segment_done.wait()

    async def finish(self):
        await self.send(event="task_finish")

    async def read_event(self):
        event = self.json(await self.recv())
        kind = event.get("event")
        if kind == "task_failed" or event.get("base_resp", {}).get("status_code", 0):
            raise TTSError("MiniMax TTS task failed")
        if kind == "task_continued" and event.get("is_final") is True:
            self.segment_done.set()
        return kind, bytes.fromhex((event.get("data") or {}).get("audio") or "") if kind == "task_continued" else None


class XfyunCloneTTS(WebSocketTTS):
    done = 2
    languages = ("Chinese", "English", "Japanese", "Korean", "Russian", "French", "Arabic", "Spanish", "Cantonese")
    max_encoded_text = 8000

    async def start(self):
        self.seq = 0
        self.sid = None
        self.pending = []
        self.pending_bytes = 0
        endpoint = urlsplit(self.profile.endpoint)
        date = formatdate(usegmt=True)
        request = f"host: {endpoint.netloc}\ndate: {date}\nGET {endpoint.path} HTTP/1.1"
        key, secret = self.env["OMNI_TTS_API_KEY"], self.env["OMNI_TTS_API_SECRET"]
        signature = b64(hmac.digest(secret.encode(), request.encode(), "sha256"))
        authorization = f'api_key="{key}", algorithm="hmac-sha256", headers="host date request-line", signature="{signature}"'
        query = urlencode({"host": endpoint.netloc, "date": date, "authorization": b64(authorization.encode())})
        await self.open(self.profile.endpoint + "?" + query)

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
        await self.send(header=header, **first, payload={"text": {
            "encoding": "utf8", "compress": "raw", "format": "plain", "status": status,
            "seq": self.seq, "text": encoded}})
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
            raise TTSError("Xfyun TTS session failed")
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

    async def start(self):
        self.session_id = uuid4().hex.encode()
        self.active = False
        key, app_id = self.env["OMNI_TTS_API_KEY"], self.env.get("OMNI_TTS_API_APP_ID")
        auth = {"X-Api-App-Id": app_id, "X-Api-Access-Key": key} if app_id else {"X-Api-Key": key}
        reused = await self.open(headers={**auth, "X-Api-Resource-Id": self.profile.model,
                                         "X-Api-Connect-Id": uuid4().hex})
        if not reused:
            await self.frame(1, session=False)
            await self.started(self.connection_started)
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
        await self.frame(100, {"event": 100, "namespace": "BidirectionalTTS",
                               "user": {"uid": self.session_id.decode()}, "req_params": request})
        await self.started(self.session_started)
        self.active = True

    async def append_text(self, text):
        await self.frame(200, {"event": 200, "namespace": "BidirectionalTTS", "req_params": {"text": text}})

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
            raise TTSError("Volcengine TTS session failed")
        return event, payload if kind == 11 and event == self.tts_response else None


class VolcengineSeed3TTS(WebSocketTTS):
    """The 3.0 JSON streaming-input API uses one connection per response."""
    done = "closed"

    async def start(self):
        endpoint = self.profile.endpoint.rstrip("/") + "/" + quote(self.voice, safe="") + "/streaming-input"
        await self.open(endpoint=endpoint, headers={"X-Api-Key": self.env["OMNI_TTS_API_KEY"],
                                                    "X-Request-Id": str(uuid4())})
        voice_settings = provider_fields(self.profile, self.voice, ("rate", "volume", "pitch"))
        if self.instruct:
            voice_settings["instructions"] = [self.instruct]
        await self.send(event="init", model_id=self.profile.model,
                        output_format={"format": "pcm", "sample_rate": RATE},
                        voice_settings=voice_settings)
        await self.started("ready")

    async def append_text(self, text):
        if text:
            await self.send(event="text", content=text)

    async def finish(self):
        await self.send(event="close")

    async def read_event(self):
        event = self.json(await self.recv())
        kind = event.get("event")
        if kind == "error":
            raise TTSError("Seed TTS 3.0 request failed")
        if kind == "audio":
            audio = event.get("audio")
            if not isinstance(audio, str):
                raise TTSError("Invalid Seed TTS 3.0 audio")
            return kind, base64.b64decode(audio, validate=True)
        if kind == "final":
            if event.get("is_final") is not True:
                raise TTSError("Invalid Seed TTS 3.0 final event")
            reason = event.get("reason")
            if reason == "TTS_STREAM_FINAL_REASON_CLOSED":
                return self.done, None
            if reason != "TTS_STREAM_FINAL_REASON_FLUSHED":
                raise TTSError("Unexpected Seed TTS 3.0 final reason")
        elif kind not in {"ready", "alignment"}:
            raise TTSError("Unknown Seed TTS 3.0 event")
        return kind, None


ADAPTERS = {"vllm": VllmTTS, "vllm_http": CompleteSpeechTTS, "openai": CompleteSpeechTTS,
            "qwen_realtime": QwenRealtimeTTS, "qwen_audio": DashScopeDuplexTTS,
            "cosyvoice": DashScopeDuplexTTS, "minimax": MiniMaxTTS, "xfyun_clone": XfyunCloneTTS,
            "volcengine": VolcengineTTS, "volcengine_seed3": VolcengineSeed3TTS}


class ResponseTTS:
    """Feed one response, with bounded backpressure and replay before the first PCM only."""

    def __init__(self, primary, fallback=None):
        self.primary, self.fallback = primary, fallback
        self.queue = asyncio.Queue(maxsize=8)
        self.text_size = 0

    def start(self, *, audio, metric):
        self.worker = asyncio.create_task(self.run(audio, metric))

    async def append_text(self, text):
        self.text_size += len(text)
        if self.text_size > MAX_TEXT:
            raise TTSError("TTS response exceeds text limit")
        await self.put(text)

    async def send_eof(self):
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

        async def attempt(adapter, pending, eof, save):
            nonlocal consumed_eof, played
            finishing = False
            first_text = True
            ok = False
            tail = b""
            total = 0

            async def feed():
                nonlocal finishing, first_text, consumed_eof

                async def submit(text):
                    nonlocal first_text
                    if save and not played:
                        replay.append(text)
                    if first_text:
                        await metric("tts_first_text", chars=len(text))
                        first_text = False
                    await adapter.append_text(text)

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
                            await metric("tts_first_audio")
                        await audio(pcm[:end])
                        total += end
                if not finishing or tail or not total:
                    raise TTSError("Incomplete TTS PCM stream")

            sender = receiver = None
            try:
                async with asyncio.timeout(adapter.profile.timeout):
                    await adapter.start()
                    sender = asyncio.create_task(feed())
                    receiver = asyncio.create_task(receive())
                    await asyncio.gather(sender, receiver)
                    ok = True
            finally:
                tasks = [task for task in (sender, receiver) if task is not None]
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                if ok:
                    await adapter.release()
                else:
                    await adapter.cancel()

        transport_errors = (TTSError, WebSocketException, httpx.HTTPError, OSError, ValueError, KeyError, TypeError)
        try:
            await attempt(self.primary, [first], False, self.fallback is not None)
        except transport_errors:
            if played or self.fallback is None:
                raise TTSError("TTS synthesis failed") from None
            await metric("tts_fallback")
            try:
                await attempt(self.fallback, replay or [first], consumed_eof, False)
            except transport_errors:
                raise TTSError("TTS fallback failed") from None
        await metric("tts_segment")
