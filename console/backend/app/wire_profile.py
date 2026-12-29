"""The single OmniDuplex v2 public wire and diagnostic subscriptions.

The protocol uses the GA event vocabulary plus declared OmniDuplex extensions.
No legacy negotiation, alias conversion, or duplicate event delivery.
"""
import json
import re
from dataclasses import dataclass, field

PROTOCOL = "od-v2"
RETIRED_EVENTS = frozenset({"conversation.item.created", "response.text.delta", "response.text.done",
                            "response.audio.delta", "response.audio.done",
                            "response.audio_transcript.delta", "response.audio_transcript.done",
                            "conversation.item.input_audio_transcription.done",
                            "input_audio_transcript.done", "asr.transcript"})
DIAGNOSTICS = {"performance", "mcp", "reasoning"}
REASONING_DELTA = "response.reasoning_summary_text.delta"
REASONING_DONE = "response.reasoning_summary_text.done"
REASONING_PREFIX = "response.reasoning"


class ReasoningLane:
    """Ephemeral, bounded display-only projection for the current response.

    A subscription is not permission to access provider-private reasoning.
    Native is the sole producer of an explicitly public summary; this lane
    trusts only the admitted route and restricts its wire shape and ownership.
    No text is retained, and no events enter trace/MCP/history observers.
    """
    MAX_CHUNK_BYTES = 4096
    MAX_RESPONSE_BYTES = 65536
    MAX_SEGMENTS = 16
    MAX_CHUNKS = 1024

    def __init__(self):
        self.response = None
        self.segments = {}
        self.bytes = self.chunks = 0
        self.cancelled = False

    @staticmethod
    def _id(value):
        return isinstance(value, str) and 0 < len(value) <= 128

    def cancel(self, event):
        rid = event.get("response_id")
        if self.response is not None and (rid is None or rid == self.response):
            self.cancelled = True

    def _finish(self, status):
        events = [{"type": REASONING_DONE, "response_id": self.response,
                   "segment_id": sid, "status": status}
                  for sid, ended in self.segments.items() if not ended]
        self.response = None
        self.segments.clear()
        self.bytes = self.chunks = 0
        self.cancelled = False
        return events

    def observe_public(self, event):
        kind = event["type"]
        response = event.get("response")
        response = response if isinstance(response, dict) else {}
        rid = event.get("response_id") or response.get("id")
        if kind == "response.created":
            events = self._finish("cancelled")
            metadata = response.get("metadata")
            if self._id(rid) and not (isinstance(metadata, dict) and metadata.get("source") == "speech"):
                self.response = rid
            return events
        if self.response is not None and kind == "response.done" and rid == self.response:
            status = response.get("status")
            return self._finish("cancelled" if self.cancelled or status == "cancelled" else
                                "completed" if status == "completed" else "failed")
        if (self.response is not None and kind == "output_audio_buffer.cleared"
                and (rid is None or rid == self.response)):
            return self._finish("cancelled")
        return []

    def project(self, event):
        kind, rid, sid = event.get("type"), event.get("response_id"), event.get("segment_id")
        if (self.response is None or self.cancelled or rid != self.response or not isinstance(sid, str)
                or re.fullmatch(r"[0-9a-f]{32}", sid) is None):
            return None
        # Only the display protocol's declared fields can reach a client.
        base = {"type", "response_id", "segment_id", "event_id", "server_event_seq"}
        projected = {"type": kind, "response_id": rid, "segment_id": sid}
        if kind == REASONING_DELTA and not event.keys() - base - {"delta"}:
            delta = event.get("delta")
            if not isinstance(delta, str) or not delta or (sid not in self.segments and not delta.strip()):
                return None
            try:
                size = len(delta.encode("utf-8"))
            except UnicodeError:
                return None
            if (self.segments.get(sid) or (sid not in self.segments and len(self.segments) >= self.MAX_SEGMENTS)
                    or size > self.MAX_CHUNK_BYTES or self.bytes + size > self.MAX_RESPONSE_BYTES
                    or self.chunks >= self.MAX_CHUNKS):
                return None
            self.segments[sid] = False
            self.bytes += size
            self.chunks += 1
            projected["delta"] = delta
            return projected
        if kind == REASONING_DONE and not event.keys() - base - {"status", "duration_ms"}:
            status = event.get("status")
            if sid not in self.segments or self.segments[sid] or status not in ("completed", "cancelled", "failed"):
                return None
            duration = event.get("duration_ms")
            if "duration_ms" in event and (type(duration) is not int or not 0 <= duration < 86_400_000):
                return None
            self.segments[sid] = True
            projected["status"] = status
            if duration is not None:
                projected["duration_ms"] = duration
            return projected
        return None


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
        if kind in RETIRED_EVENTS or (isinstance(kind, str) and kind.startswith(REASONING_PREFIX)):
            return None
        if kind is not None and kind not in {
            "session.created", "session.updated", "response.created",
            "rate_limits.updated", "response.output_audio_transcript.delta",
        }:
            return raw
        event = json.loads(raw)
        kind = event["type"]
        if kind in RETIRED_EVENTS or (isinstance(kind, str) and kind.startswith(REASONING_PREFIX)):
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
