"""Typed provisional transcript event; registered on both Native IPC ends."""
from dataclasses import dataclass
from vllm_omni.protocol.realtime.events import RealtimeEvent

MAX_TEXT = 16384

@dataclass(frozen=True, slots=True, kw_only=True)
class InputTranscriptionPartial(RealtimeEvent):
    wire_type = "conversation.item.input_audio_transcription.partial"
    item_id: str | None = None
    content_index: int = 0
    revision: int = 0
    partial_transcript: str = ""
    discarded: bool = False


def project_partial(event):
    item, revision, text = (event.get(k) for k in ("realtime_item_id", "revision", "partial_transcript"))
    if (not isinstance(item, str) or not 0 < len(item) <= 256 or type(revision) is not int
            or not 0 < revision or not isinstance(text, str) or len(text) > MAX_TEXT):
        return []
    return [InputTranscriptionPartial(item_id=item, revision=revision, partial_transcript=text,
                                      discarded=event.get("discarded") is True)]
