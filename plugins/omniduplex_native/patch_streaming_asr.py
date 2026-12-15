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
                payload.pop("_api_asr_timing", None)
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
            # Resolve only the actual committed unit after native splitting.
            # ASR routing comes from the verified session, never input payload.
            from omniduplex_native.api_asr_routes import ASR_INFO
            asr_route = session.runtime_config.get(ASR_INFO)
            if final and asr_route and isinstance(payload, dict) and payload.get("audio"):
                if self._ctx.run.closing:
                    return True, False
                from omniduplex_native.api_asr_worker import committed_transcript
                from omniduplex_native.api_asr_observation import recognize_current_turn
                from time import perf_counter
                epoch = session.epoch
                def asr_is_current():
                    return (not self._ctx.run.closing and session.epoch == epoch
                            and session.runtime_config.get(ASR_INFO) == asr_route)
                asr_started = perf_counter()
                streaming_text = await recognize_current_turn(
                    committed_transcript, asr_route, payload, self._out.emit,
                    epoch=epoch, is_current=asr_is_current)
                asr_finished = perf_counter()
                if streaming_text is None or not asr_is_current():
                    return True, False
                payload["_streaming_asr_text"] = streaming_text
                payload["_api_asr_timing"] = (asr_started, asr_finished)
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

def edit(module, edits):
    spec = importlib.util.find_spec(module)
    if spec is None or not spec.origin:
        raise RuntimeError("Cannot locate native model channel")
    path = Path(spec.origin)
    source = path.read_text()
    for before, after in edits:
        if after in source:
            continue
        if source.count(before) != 1:
            raise RuntimeError("Unsupported native streaming ASR hook")
        source = source.replace(before, after)
    compile(source, str(path), "exec")
    path.write_text(source)


def patch():
    edit("vllm_omni.engine.duplex.session.model_channel", EDITS)
    edit("vllm_omni.engine.duplex.session.engine_session", [(
        "        extra_body = self.config.extra_body\n        realtime_tools = _copy_list(extra_body.get(\"realtime_tools\"))\n",
        """        # Ack the actual verified runtime route, never the client config.
        from omniduplex_native.api_asr_routes import ASR_ACK_FIELD, bound_route
        asr_bound_route = bound_route(self.runtime_config)
        if asr_bound_route is not None:
            payload[ASR_ACK_FIELD] = asr_bound_route
        extra_body = self.config.extra_body
        realtime_tools = _copy_list(extra_body.get("realtime_tools"))
""",
    )])


if __name__ == "__main__":
    patch()
