"""Install a guarded hook at the pinned native session submission boundary."""
import importlib.util
from pathlib import Path

EDITS = [
    (
        "            payload, remaining_input = self._ctx.plugin.split_transcription_input(payload)\n",
        """            # Only the server-owned buffer can supply an ASR result.
            if isinstance(payload, dict):
                payload = dict(payload)
                payload.pop("_streaming_asr_text", None)
            streaming_text = None
            from omniduplex_native.streaming_asr import StreamingCommitBuffer
            buffer = self._ctx.model_state.audio_buffer
            if final and isinstance(buffer, StreamingCommitBuffer):
                streaming_text = await buffer.resolve(payload)
                if streaming_text:
                    payload["_streaming_asr_text"] = streaming_text
            if expected_epoch is not None and session.epoch != expected_epoch:
                return True, False
            payload, remaining_input = self._ctx.plugin.split_transcription_input(payload)
"""
    ),
    (
        "        self._mark_accepted_append_request_start(payload)\n",
        """        if streaming_text and isinstance(payload, dict):
            item_id = payload.get("realtime_item_id")
            if isinstance(item_id, str) and session.update_input_transcript(
                item_id, streaming_text, audio_part=input_audio_part
            ):
                self._out.emit({"type": "input.transcribed", "transcript": streaming_text,
                                "epoch": session.epoch, "realtime_item_id": item_id})
        self._mark_accepted_append_request_start(payload)
"""
    ),
]

def patch():
    spec = importlib.util.find_spec("vllm_omni.engine.duplex.session.model_channel")
    if spec is None or not spec.origin:
        raise RuntimeError("Cannot locate native model channel")
    path = Path(spec.origin)
    source = path.read_text()
    for before, after in EDITS:
        if after in source:
            continue
        if source.count(before) != 1:
            raise RuntimeError("Unsupported native streaming ASR hook")
        source = source.replace(before, after)
    compile(source, str(path), "exec")
    path.write_text(source)

if __name__ == "__main__":
    patch()
