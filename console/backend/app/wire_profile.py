"""The single OmniDuplex v2 public wire and diagnostic subscriptions.

The protocol uses the GA event vocabulary plus declared OmniDuplex extensions.
No legacy negotiation, alias conversion, or duplicate event delivery.
"""
import json
from dataclasses import dataclass, field

PROTOCOL = "od-v2"
RETIRED_EVENTS = frozenset({"conversation.item.created", "response.text.delta", "response.text.done",
                            "response.audio.delta", "response.audio.done",
                            "response.audio_transcript.delta", "response.audio_transcript.done",
                            "conversation.item.input_audio_transcription.done",
                            "input_audio_transcript.done", "asr.transcript"})
DIAGNOSTICS = {"performance", "mcp"}


@dataclass
class WireProfile:
    diagnostics: frozenset[str] = field(default_factory=frozenset)
    ga_session: bool = False
    ga_audio_requested: bool = False
    ga_audio_confirmed: bool = False

    @classmethod
    def from_query(cls, params):
        names = params.getlist("protocol")
        diagnostics = params.getlist("diagnostics")
        if len(names) > 1 or len(diagnostics) > 1:
            raise ValueError("invalid_wire_profile")
        if names and names[0] != PROTOCOL:
            raise ValueError("invalid_wire_profile")
        channels = diagnostics[0].split(",") if diagnostics and diagnostics[0] else []
        if len(set(channels)) != len(channels) or set(channels) - DIAGNOSTICS:
            raise ValueError("invalid_wire_diagnostics")
        return cls(frozenset(channels))

    def normalize_upload(self, event):
        """Normalize the explicitly supported GA-shaped subset before policy.

        A GA default of 24 kHz input cannot be interpreted as 16 kHz. Require
        an explicit 16 kHz PCM input format before accepting its audio; this
        profile does not silently resample or implement every GA option.
        """
        if event["type"] == "input_audio_buffer.append" and self.ga_session:
            if (not self.ga_audio_confirmed or event.get("sample_rate_hz", 16000) != 16000
                    or event.get("sample_rate", 16000) != 16000
                    or event.get("format", "pcm16") != "pcm16"):
                raise ValueError("unsupported_ga_audio_format")
            return
        session = event.get("session")
        if event["type"] != "session.update" or not isinstance(session, dict):
            return
        ga_fields = {"type", "output_modalities", "max_output_tokens"}
        if not self.ga_session and not session.keys() & ga_fields:
            return
        self.ga_session = True
        if session.pop("type", "realtime") != "realtime":
            raise ValueError("unsupported_ga_session_type")
        if "output_modalities" in session:
            modes = session.pop("output_modalities")
            if "modalities" in session or modes not in (["audio"], ["text"]):
                raise ValueError("unsupported_ga_output_modalities")
            session["modalities"] = ["text", "audio"] if modes == ["audio"] else ["text"]
        if "max_output_tokens" in session:
            tokens = session.pop("max_output_tokens")
            if (type(tokens) is not int or tokens <= 0
                    or {"max_tokens", "max_response_output_tokens"} & session.keys()):
                raise ValueError("unsupported_ga_max_output_tokens")
            # Existing model schema and application policy retain authority.
            session["max_tokens"] = tokens
        if "audio" in session:
            audio = session["audio"]
            if not isinstance(audio, dict) or audio.keys() - {"input", "output"}:
                raise ValueError("unsupported_ga_audio_options")
            for direction, rate in (("input", 16000), ("output", 24000)):
                if direction not in audio:
                    continue
                config = audio[direction]
                allowed = {"format", "turn_detection"} if direction == "input" else {"format"}
                if not isinstance(config, dict) or config.keys() - allowed:
                    raise ValueError("unsupported_ga_audio_options")
                if "format" in config:
                    if config["format"] != {"type": "audio/pcm", "rate": rate}:
                        raise ValueError("unsupported_ga_audio_format")
                    if direction == "input":
                        self.ga_audio_requested = True
                        self.ga_audio_confirmed = False
                        if ("sample_rate_hz" in session and session["sample_rate_hz"] != rate
                                or session.get("input_audio_format", "pcm16") != "pcm16"):
                            raise ValueError("conflicting_ga_audio_format")
                        session["sample_rate_hz"] = rate
                        session["input_audio_format"] = "pcm16"
                    elif session.get("output_audio_format", "pcm16") != "pcm16":
                        raise ValueError("conflicting_ga_audio_format")
                if direction == "input" and "turn_detection" in config:
                    turn = config.pop("turn_detection")
                    if "turn_detection" in session and session["turn_detection"] != turn:
                        raise ValueError("conflicting_turn_detection")
                    session["turn_detection"] = turn
        if (session.get("sample_rate_hz", 16000) != 16000
                or session.get("input_audio_format", "pcm16") != "pcm16"
                or session.get("output_audio_format", "pcm16") != "pcm16"):
            raise ValueError("unsupported_ga_audio_format")

    def project(self, raw: str, kind: str | None = None) -> str | None:
        # Noncanonical events cannot be forwarded; do not translate or double
        # publish them. The matching Native patch removes them at the source.
        if kind in RETIRED_EVENTS:
            return None
        if kind is not None and kind not in {
            "session.created", "session.updated", "response.created",
            "rate_limits.updated", "response.output_audio_transcript.delta",
        }:
            return raw
        event = json.loads(raw)
        kind = event["type"]
        if kind in RETIRED_EVENTS:
            return None
        if kind in {"session.created", "session.updated"}:
            session = event.get("session")
            if isinstance(session, dict):
                if kind == "session.updated" and self.ga_audio_requested:
                    audio = session.get("audio")
                    input_config = audio.get("input") if isinstance(audio, dict) else None
                    format_ = input_config.get("format") if isinstance(input_config, dict) else None
                    # Output-only hot updates need not repeat an already
                    # confirmed input format. A new input declaration reset
                    # that confirmation before the ACK; a mismatched explicit
                    # readback always invalidates it.
                    if format_ is not None:
                        self.ga_audio_confirmed = format_ == {"type":"audio/pcm","rate":16000}
                modes = session.get("modalities")
                if isinstance(modes, list) and modes:
                    session["output_modalities"] = ["audio"] if "audio" in modes else ["text"]
                    return json.dumps(event, allow_nan=False, separators=(",", ":"))
        if kind == "response.created":
            response = event.get("response")
            modes = response.get("modalities") if isinstance(response, dict) else None
            if isinstance(modes, list) and modes:
                response["output_modalities"] = ["audio"] if "audio" in modes else ["text"]
                return json.dumps(event, allow_nan=False, separators=(",", ":"))
        if kind == "rate_limits.updated" and event.get("rate_limits") == []:
            return None
        if kind == "response.output_audio_transcript.delta" and event.get("delta") == "" and not event.get("metadata"):
            return None
        return raw

    def wants(self, channel):
        return channel in self.diagnostics
