"""Strict model-native voice-session contract for the isolated MiniCPM route.

The public Gateway model is an application type, not an arbitrary upstream
model identifier. Continuous audio is model-owned; no cascade commit/create,
tool, sampling, reference-media or judge options are accepted.
"""
from dataclasses import dataclass, field
from collections import OrderedDict
from fractions import Fraction
import base64
import binascii
import math

MODEL = "minicpm-o"
NATIVE_MODEL = "openbmb/MiniCPM-o-4_5"
VOICE_FIELDS = {
    "modalities": ["audio", "text"],
    "input_audio_format": "pcm16",
    "output_audio_format": "pcm16",
    "turn_detection": None,
    "overlap_policy": "listen_only",
    "playback_commit_policy": "ack_only",
    "extra_body": {"auto_response": True, "force_listen_count": 0},
}
EVENT_FIELDS = {
    "input_audio_buffer.append": {"audio", "format", "sample_rate_hz", "duration_ms", "audio_end_ms"},
    "response.cancel": {"response_id"},
    "output_audio_buffer.clear": {"response_id"},
    "playback.ack": {"response_id", "item_id", "played_ms", "committed_ms"},
    "session.heartbeat": set(),
    "session.close": set(),
}


def validate_defaults(values):
    """No stale cascade defaults may travel to the separate model."""
    if set(values) - {"allow_override", "instructions"}:
        raise ValueError("unsupported_e2e_defaults")
    if type(values.get("allow_override", True)) is not bool:
        raise ValueError("invalid_e2e_defaults")
    prompt = values.get("instructions")
    if prompt is not None and (not isinstance(prompt, str) or len(prompt) > 8000):
        raise ValueError("invalid_e2e_instructions")


@dataclass
class VoiceSession:
    defaults: dict
    requested: bool = False
    ready: bool = False
    responses: OrderedDict = field(default_factory=OrderedDict)
    latest: str | None = None
    expected_prompt: str | None = None

    def __post_init__(self):
        validate_defaults(self.defaults)

    def initial(self, event):
        if self.requested or set(event) - {"type", "event_id", "session"}:
            raise ValueError("e2e_session_locked")
        session = event.get("session")
        if not isinstance(session, dict) or set(session) - (VOICE_FIELDS.keys() | {"model", "instructions", "sample_rate_hz", "audio"}):
            raise ValueError("unsupported_e2e_session")
        if session.get("model", MODEL) != MODEL:
            raise ValueError("invalid_e2e_model")
        for key, expected in VOICE_FIELDS.items():
            if key not in session:
                continue
            actual = session[key]
            if key == "modalities":
                if actual not in (["audio", "text"], ["text", "audio"]):
                    raise ValueError("unsupported_e2e_modality")
            elif key == "extra_body":
                if (not isinstance(actual, dict) or set(actual) - expected.keys()
                        or any(type(actual[k]) is not type(expected[k]) or actual[k] != expected[k] for k in actual)):
                    raise ValueError("unsupported_e2e_options")
            elif actual != expected:
                raise ValueError("unsupported_e2e_options")
        audio = session.get("audio")
        if audio is not None:
            if (not isinstance(audio, dict) or audio.keys() - {"input", "output"} or
                    any(not isinstance(value, dict) or value.keys() - {"format", "turn_detection"} or
                        ("format" in value and value["format"] != {"type":"audio/pcm", "rate":16000 if direction == "input" else 24000}) or
                        value.get("turn_detection") is not None
                        for direction, value in audio.items())):
                raise ValueError("unsupported_e2e_audio_format")
        if session.get("sample_rate_hz", 16000) != 16000:
            raise ValueError("unsupported_e2e_audio_format")
        base = {**VOICE_FIELDS, "model": NATIVE_MODEL}
        prompt = self.defaults.get("instructions")
        if "instructions" in session:
            override = session["instructions"]
            if not isinstance(override, str) or len(override) > 8000:
                raise ValueError("invalid_e2e_instructions")
            if not self.defaults.get("allow_override", True) and override != prompt:
                raise ValueError("e2e_override_locked")
            prompt = override if override.strip() else None
        if prompt:
            base["instructions"] = prompt
        self.expected_prompt = prompt
        self.requested = True
        # Copies protect the immutable protocol defaults against downstream edits.
        return {**event, "session": {**base, "modalities": list(base["modalities"]),
                                     "extra_body": dict(base["extra_body"])}}

    def confirm(self, event):
        """Only a real model-native session readback opens the audio gate."""
        if event.get("type") not in {"session.created", "session.updated"}:
            return False
        if not self.requested:
            raise ValueError("e2e_session_unconfirmed")
        session = event.get("session")
        if not isinstance(session, dict) or session.get("model") != NATIVE_MODEL:
            raise ValueError("e2e_session_unconfirmed")
        caps = session.get("capabilities", {})
        if not isinstance(caps, dict) or caps.get("requires_video_input") is True:
            raise ValueError("e2e_audio_only_unavailable")
        if self.expected_prompt and session.get("instructions") != self.expected_prompt:
            raise ValueError("e2e_session_unconfirmed")
        if session.get("turn_detection") is not None or session.get("overlap_policy") != "listen_only":
            raise ValueError("e2e_session_unconfirmed")
        if session.get("input_audio_format") != "pcm16" or session.get("output_audio_format") != "pcm16":
            raise ValueError("e2e_session_unconfirmed")
        if session.get("modalities") not in (["audio", "text"], ["text", "audio"]):
            raise ValueError("e2e_session_unconfirmed")
        if session.get("playback_commit_policy") != "ack_only":
            raise ValueError("e2e_session_unconfirmed")
        self.ready = True
        return True

    def upload(self, event):
        if "event_id" in event and (not isinstance(event["event_id"],str) or not 0<len(event["event_id"])<=128):
            raise ValueError("invalid_e2e_event_id")
        kind = event.get("type")
        if kind == "session.update":
            return self.initial(event)
        if kind not in EVENT_FIELDS or set(event) - (EVENT_FIELDS[kind] | {"type", "event_id"}):
            raise ValueError("unsupported_e2e_event")
        if not self.ready and kind not in {"session.close", "session.heartbeat"}:
            raise ValueError("e2e_session_unconfirmed")
        if kind == "input_audio_buffer.append":
            self._audio(event)
        if kind in {"response.cancel", "output_audio_buffer.clear", "playback.ack"}:
            return self._control(kind, event)
        return event

    def _control(self, kind, event):
        rid = event.get("response_id") or self.latest
        if not isinstance(rid, str) or rid not in self.responses:
            raise ValueError("unowned_e2e_response")
        row = self.responses[rid]
        if kind in {"response.cancel", "output_audio_buffer.clear"}:
            # Explicit identity prevents stale clear/cancel affecting a new turn.
            if kind == "response.cancel" and (row.done or row.cancelled or rid != self.latest):
                return None
            if kind == "output_audio_buffer.clear" and row.cleared:
                return None
            if kind == "output_audio_buffer.clear":
                row.cleared = True
            row.cancelled = True
            return {**event, "response_id": rid}
        if row.cancelled or row.cleared:
            return None
        item = event.get("item_id")
        if not row.item or item != row.item:
            raise ValueError("unowned_e2e_playback")
        played, committed = event.get("played_ms"), event.get("committed_ms")
        if (type(played) is not int or type(committed) is not int or
                not 0 <= committed <= played <= int(row.duration) or
                played < row.played or committed < row.committed):
            raise ValueError("invalid_e2e_playback")
        if (played, committed) == (row.played, row.committed):
            return None
        row.played, row.committed = played, committed
        return {**event, "response_id": rid}

    def observe(self, event):
        """Validate actual media ownership and ignore stale output, never create a terminal event."""
        kind = event.get("type")
        if kind in ("session.created", "session.updated"):
            self.confirm(event)
            return True
        if kind.startswith("session.") or kind == "error":
            return True
        if not self.ready:
            raise ValueError("e2e_session_unconfirmed")
        response = event.get("response")
        response = response if isinstance(response, dict) else {}
        rid = event.get("response_id") or response.get("id")
        if kind == "response.created":
            if not isinstance(rid, str) or not 0<len(rid)<=128 or rid in self.responses:
                raise ValueError("invalid_e2e_response")
            if len(self.responses) >= 64:
                key, old = next(iter(self.responses.items()))
                if not (old.done and (old.cancelled or old.committed >= int(old.duration))):
                    raise ValueError("e2e_playback_limit")
                self.responses.pop(key)
            # A Native model may drain an old Talker request while a new turn begins.
            # Keep both bounded response identities; only the latest generation may be cancelled.
            self.responses[rid] = Playback()
            self.latest = rid
        elif kind == "output_audio_buffer.cleared":
            if isinstance(rid,str) and rid in self.responses:
                self.responses[rid].cleared = True
                self.responses[rid].cancelled = True
        elif kind == "response.done":
            if not isinstance(rid, str) or rid not in self.responses:
                raise ValueError("unowned_e2e_response")
            row = self.responses[rid]
            if row.done:
                return False
            row.done = True
            if response.get("status") == "cancelled":
                row.cancelled = True
        elif kind in {"response.speak", "response.output_audio.delta", "response.output_audio_transcript.delta", "response.output_text.delta"}:
            if not isinstance(rid, str) or rid not in self.responses:
                return False
            row = self.responses[rid]
            if row.done or row.cancelled:
                return False
            if kind == "response.output_audio.delta":
                data = event.get("delta")
                rate = event.get("sample_rate_hz")
                if (event.get("format", "pcm16") != "pcm16" or type(rate) is not int or
                        not 8000 <= rate <= 48000 or not isinstance(data,str) or len(data)>2**22):
                    raise ValueError("invalid_e2e_output")
                pcm = base64.b64decode(data, validate=True)
                item = event.get("item_id")
                if not pcm or len(pcm)%2 or not isinstance(item,str) or not item or (row.item and row.item != item):
                    raise ValueError("invalid_e2e_output")
                if row.sample_rate is not None and row.sample_rate != rate:
                    raise ValueError("e2e_response_sample_rate_changed")
                row.item, row.sample_rate = item, rate
                row.duration += Fraction(len(pcm)*500, rate)
                metadata=event.get("metadata")
                if isinstance(metadata,dict) and type(metadata.get("epoch")) is int:
                    # Native epoch is a session fence; a draining older response may have
                    # current-epoch metadata. The response/item pair owns this PCM.
                    row.epoch = metadata["epoch"]
        return True

    @staticmethod
    def _audio(event):
        value = event.get("audio")
        if not isinstance(value, str) or not value or len(value) > 128000:
            raise ValueError("invalid_e2e_audio")
        try:
            pcm = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("invalid_e2e_audio") from None
        if not pcm or len(pcm) % 2 or len(pcm) > 96000:
            raise ValueError("invalid_e2e_audio")
        if event.get("sample_rate_hz", 16000) != 16000 or event.get("format", "pcm16") != "pcm16":
            raise ValueError("unsupported_e2e_audio_format")
        for key in ("duration_ms", "audio_end_ms"):
            if key in event and (type(event[key]) not in (float, int)
                                 or not 0 <= event[key] <= 86_400_000 or not math.isfinite(event[key])):
                raise ValueError("invalid_e2e_audio_timing")
        if "duration_ms" in event and abs(event["duration_ms"] - len(pcm) / 32) > 1:
            raise ValueError("invalid_e2e_audio_timing")


@dataclass
class Playback:
    item: str | None = None
    sample_rate: int | None = None
    duration: Fraction = Fraction(0)
    epoch: int | None = None
    played: int = 0
    committed: int = 0
    done: bool = False
    cancelled: bool = False
    cleared: bool = False
