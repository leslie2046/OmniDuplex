"""Browser-only Playground input and correlated Native output updates."""
import re

from pydantic import ValidationError

from .protocol import SEMANTIC_INTERRUPT
from .session_defaults import SmartTurnParameters

START = "console_playground_mode"
OPEN_ACK = "console_playground_output"
UPDATE = "console.output.update"
ERROR = "console.output.error"
NATIVE_ID = "omniduplex_console_output_id"
NATIVE_CAPABLE = "omniduplex_console_output_updates"
NATIVE_OUTPUT_ONLY = "omniduplex_console_output_only"
NATIVE_TURN = "omniduplex_console_turn_detection"
TURN_ACK = "console_playground_turn"


def turn_parameters(value):
    """Only explicit complete values; do not let app default injection fill a partial trial."""
    if not isinstance(value, dict):
        raise ValueError("invalid_playground_turn")
    if value.get("type") == "server_vad" and set(value) == {"type", "silence_duration_ms"}:
        n = value["silence_duration_ms"]
        if type(n) is int and 32 <= n <= 8000:
            return dict(value)
    if value.get("type") == "semantic_vad":
        try:
            params = SmartTurnParameters.model_validate({k: v for k, v in value.items() if k != "type"})
        except ValidationError:
            raise ValueError("invalid_playground_turn") from None
        return {"type": "semantic_vad", **params.model_dump()}
    raise ValueError("invalid_playground_turn")


_VALID_ID = re.compile(r"pg-[a-f0-9-]{36}")


def valid_id(value):
    return isinstance(value, str) and _VALID_ID.fullmatch(value) is not None


def output_modalities(audio):
    return ["text", "audio"] if audio else ["text"]


class PlaygroundModes:
    def __init__(self, *, browser, cascade, defaults, turn_route=False):
        self.browser = browser
        self.cascade = cascade
        self.defaults = defaults
        self.turn_route = turn_route
        self.turn = None
        self.turn_confirmed = False
        self.text = None
        self.audio = None
        self.hot = False
        self.output_only = False
        self.pending = None
        self.seen_ids = set()

    @property
    def negotiated(self):
        return self.text is not None

    def initial(self, event, *, already_open=False):
        if event["type"] != "session.update" or not isinstance(event.get("session"), dict):
            return None
        session = event["session"]
        extra = session.get("extra_body")
        if self.negotiated:
            # The approved UI only changes output after opening. Do not allow
            # a raw follow-up to bypass the restricted command or app lock.
            raise ValueError("playground_session_options_locked")
        if not isinstance(extra, dict) or START not in extra:
            return None
        request = extra.pop(START)
        if (already_open or not self.browser or not isinstance(request, dict)
                or not {"id", "input", "audio"} <= set(request) <= {"id", "input", "audio", "turn"}
                or not valid_id(request["id"]) or request["input"] not in ("voice", "text")
                or type(request["audio"]) is not bool or "event_id" in event):
            raise ValueError("invalid_playground_options")
        audio = request["audio"]
        if not self.defaults.allow_override:
            if self.defaults.output_text is False:
                raise ValueError("playground_requires_text_output")
            audio = self.defaults.output_audio if self.defaults.output_audio is not None else audio
        self.text = request["input"] == "text"
        if self.text and audio and not self.cascade:
            raise ValueError("playground_combination_unsupported")
        if self.text and session.get("turn_detection") is not None:
            raise ValueError("playground_input_locked")
        if "turn" in request:
            if (self.text or not self.cascade or not self.turn_route or not self.defaults.allow_override):
                raise ValueError("playground_turn_unavailable")
            self.turn = turn_parameters(request["turn"])
            policy = session.get("overlap_policy", self.defaults.overlap_policy)
            session["turn_detection"] = {
                **self.turn, "create_response": True,
                "interrupt_response": policy not in ("listen_only", "semantic_interrupt"),
            }
            if self.turn["type"] == "semantic_vad":
                session["turn_detection"]["eagerness"] = "auto"
        session["modalities"] = output_modalities(audio)
        event["event_id"] = request["id"]
        self.pending = (request["id"], audio, True)
        self.seen_ids.add(request["id"])
        return request["id"]

    def validate_input(self, event):
        if self.text and event["type"] in ("input_audio_buffer.append", "input_audio_buffer.commit"):
            raise ValueError("playground_text_input_only")

    def next_output(self, event):
        if (not self.browser or not self.negotiated or set(event) != {"type", "request_id", "audio"}
                or not valid_id(event["request_id"]) or type(event["audio"]) is not bool):
            raise ValueError("invalid_playground_output")
        id_, audio = event["request_id"], event["audio"]
        if not self.hot or self.pending is not None or id_ in self.seen_ids or len(self.seen_ids) >= 128:
            return {"type": ERROR, "request_id": id_, "code": "playground_output_unavailable"}
        self.seen_ids.add(id_)
        self.pending = (id_, audio, False)
        return {"type": "session.update", "event_id": id_, "session": {"modalities": output_modalities(audio)}}

    def prepare_native(self, event, request_id):
        if request_id:
            # This metadata is not on the public client allowlist. Native
            # persists it through normal configuration and echoes it with the
            # effective modalities in the actual session.updated.
            metadata = {NATIVE_ID: request_id}
            if self.output_only and self.pending and request_id == self.pending[0] and not self.pending[2]:
                metadata[NATIVE_OUTPUT_ONLY] = True
            event["session"]["metadata"] = metadata

    def reconcile(self, event):
        if not self.negotiated:
            return event
        pending = self.pending
        if event["type"] == "error" and pending is not None and not pending[2]:
            details = event.get("error")
            if isinstance(details, dict) and details.get("event_id") == pending[0]:
                self.pending = None
                return {"type": ERROR, "request_id": pending[0], "code": "playground_output_rejected"}
        if event["type"] not in ("session.created", "session.updated"):
            return event
        session = event.get("session")
        if not isinstance(session, dict):
            return event
        confirmed_turn = session.pop(NATIVE_TURN, None)
        capability = session.pop(NATIVE_CAPABLE, None) is True
        orthogonal = session.pop(NATIVE_OUTPUT_ONLY, None) is True
        meta = session.get("metadata")
        echoed = meta.pop(NATIVE_ID, None) if isinstance(meta, dict) else None
        if isinstance(meta, dict):
            meta.pop(NATIVE_OUTPUT_ONLY, None)
            if not meta:
                session.pop("metadata", None)
        # On first open the upstream projector emits both events from the
        # same snapshot. Strip private proof from either, but only a matched
        # session.updated may confirm the requested turn and open input.
        if event["type"] == "session.created" or pending is None or echoed != pending[0]:
            return event
        id_, requested, initial = pending
        modes = session.get("modalities")
        if (not isinstance(modes, list) or any(m not in ("text", "audio") for m in modes)
                or modes.count("text") != 1 or len(set(modes)) != len(modes)):
            # Never accept a malformed acknowledgement or guess effective
            # state. Browser times out and asks to reconnect.
            return event
        audio = "audio" in modes
        if not initial and audio != requested:
            # A valid matched echo can report the actual unchanged value, but
            # that is not a successful switch. If anything else changed the
            # mode, require a reconnect to safely resync.
            if audio == self.audio:
                self.pending = None
                return {"type": ERROR, "request_id": id_, "code": "playground_output_rejected"}
            return event
        if initial and self.turn is not None:
            # This field is generated from the adopted detector, not the request/config echo.
            if turn_parameters(confirmed_turn) != self.turn or not (capability and orthogonal):
                raise ValueError("playground_turn_unconfirmed")
            self.turn_confirmed = True
            event[TURN_ACK] = {"request_id": id_, "parameters": confirmed_turn}
        was_output_only = self.output_only
        if not initial and was_output_only and not (orthogonal and capability):
            return event
        self.pending = None
        self.audio = audio
        # A new Head positively acknowledges the output-only path. Never use
        # the ordinary update on a semantic session, or silently downgrade.
        self.output_only = bool(capability and orthogonal and self.cascade and self.defaults.allow_override)
        self.hot = bool(capability and self.cascade and self.defaults.allow_override
                        and (self.output_only or session.get(SEMANTIC_INTERRUPT) is not True))
        event[OPEN_ACK] = {"request_id": id_, "audio": audio, "can_update": self.hot}
        return event
