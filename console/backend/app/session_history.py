"""Private conversation records. Never copy a wire event or attach content to a trace."""
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from .access import now
from .api_binding import is_local
from .model_display import Role, local_models, model_label
from .api_route_proof import TTS_WIRE_PARAMETERS, redact

LIMIT = 16384
SECRET = re.compile(r"od_sk_[a-zA-Z0-9_-]+|Bearer\s+[^\s,]+", re.I)


def clean(text):
    return SECRET.sub("[已隐藏]", redact(text.replace("\x00", "").encode("utf8", "replace").decode()))


def label(value):
    return clean(value) if isinstance(value, str) and 0 < len(value) <= 128 else None


class ConnectionParameters(BaseModel):
    asr: str | None
    llm: str | None
    tts: str | None
    speaker: str | None
    temperature: float | None
    max_tokens: int | None
    detection: Literal["semantic_vad", "server_vad", "manual"] | None
    overlap: Literal["barge_in_on_speech", "listen_only", "semantic_interrupt"] | None
    modalities: list[Literal["audio", "text"]]
    model_names: dict[Role, str] | None = None


def snapshot(session, grant):
    """Already merged and locked by SessionPolicy. Only the initial acknowledged update."""
    extra = session.get("extra_body", {})
    voice = extra.get(TTS_WIRE_PARAMETERS, {}).get("voice") if grant.tts_binding else extra.get("tts_speaker")
    if grant.tts_profile and not voice:
        voice = grant.tts_profile[0].default_voice
    turn = session.get("turn_detection", {})
    detection = "manual" if turn is None else turn.get("type") if isinstance(turn, dict) else None
    overlap = "semantic_interrupt" if extra.get("omniduplex_semantic_interrupt") is True else session.get("overlap_policy")
    modes = session.get("modalities")
    temperature = session.get("temperature")
    maximum = session.get("max_response_output_tokens", session.get("max_tokens"))
    bindings = {"asr":grant.asr_binding, "llm":grant.binding, "tts":grant.tts_binding}
    names = {role:name for role,binding in bindings.items() if binding and not is_local(binding)
             and getattr(binding, "provider_name", None)
             and (name := label(model_label(binding.provider_name, binding.model_id)))}
    return ConnectionParameters(
        asr=label(getattr(grant.asr_binding, "model_id", None)),
        llm=label(getattr(grant.binding, "model_id", None)) if not is_local(grant.binding) else None,
        tts=label(getattr(grant.tts_binding, "model_id", None)),
        speaker=label(voice),
        temperature=temperature if type(temperature) in (int, float) and 0 <= temperature <= 2 else None,
        max_tokens=maximum if type(maximum) is int and 0 < maximum <= 2**31-1 else None,
        detection=detection if detection in ("manual", "semantic_vad", "server_vad") else None,
        overlap=overlap if overlap in ("barge_in_on_speech", "listen_only", "semantic_interrupt") else None,
        modalities=[m for m in ("audio", "text") if isinstance(modes, list) and m in modes],
        model_names=names or None,
    ).model_dump()


def confirm_local_models(parameters, declaration, grant):
    """Record only initial Native-acknowledged identity; never replace API bindings."""
    names = dict(parameters.get("model_names") or {})
    locals_by_role = {"asr": not grant.asr_binding, "llm": not grant.binding or is_local(grant.binding),
                      "tts": not grant.tts_binding}
    for role, name in local_models(declaration).items():
        if locals_by_role.get(role):
            names[role] = model_label(None, name)
    if names:
        parameters["model_names"] = names


def confirm_local_parameters(parameters, session, grant):
    """Complete the initial snapshot with actual Native-acknowledged values.

    Native local TTS materializes the resolved speaker in runtime_config.
    Hosted routes retain the signed Provider configuration, not local defaults.
    Absent/invalid readback does not invent a value or erase an explicit request.
    """
    if grant.model != "cascade":
        return
    if not grant.tts_binding:
        readback = session.get("tts_parameters")
        if isinstance(readback, dict) and (voice := label(readback.get("tts_speaker"))):
            parameters["speaker"] = voice
    if not grant.binding or is_local(grant.binding):
        temperature = session.get("temperature")
        if type(temperature) in (int, float) and 0 <= temperature <= 2:
            parameters["temperature"] = temperature


@dataclass
class Reply:
    """Text and spoken transcripts may mirror one another. Keep a single channel."""
    text: str = field(default="", repr=False)
    transcript: str = field(default="", repr=False)
    at: datetime | None = None

    def receive(self, event):
        kind = event["type"]
        audio = "audio_transcript" in kind
        channel = "transcript" if audio else "text"
        value = event.get(channel) or event.get("delta")
        if not isinstance(value, str) or not value:
            return
        if self.at is None:
            self.at = now()
        prefix = getattr(self, channel) if kind.endswith(".delta") else ""
        if len(prefix) <= LIMIT:
            setattr(self, channel, prefix + value[:LIMIT+1-len(prefix)])

    def final(self, response=None):
        if self.text.strip() or self.transcript.strip():
            return self.text if self.text.strip() else self.transcript
        output = (response or {}).get("output")
        for item in output if isinstance(output, list) else ():
            if not isinstance(item, dict) or item.get("type") != "message" or item.get("role") != "assistant":
                continue
            parts = item.get("content")
            for part in parts if isinstance(parts, list) else ():
                if not isinstance(part, dict):
                    continue
                if part.get("type") in ("text", "output_text"):
                    self.receive({"type":"response.output_text.delta", "delta":part.get("text")})
                elif part.get("type") in ("audio", "output_audio"):
                    self.receive({"type":"response.output_audio_transcript.delta", "delta":part.get("transcript")})
        return self.text if self.text.strip() else self.transcript


def message(session_id, ref, role, text, at=None):
    return ("message", dict(session_id=session_id, id=ref, role=role, observed_at=at or now(),
                            content=clean(text[:LIMIT]) + ("…（已截断）" if len(text)>LIMIT else "")))
