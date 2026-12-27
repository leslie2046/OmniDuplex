"""Correct the pinned Realtime wire projection without changing turn ownership."""
from omniduplex_native.patch_streaming_asr import edit

RUNNER = "vllm_omni.engine.duplex.session.runner"
EVENTS = "vllm_omni.engine.duplex.realtime_events"

# Only the append branch emits unbound idle notices for every silent frame.
# The explicit empty commit still emits its terminal decision/acknowledgement.
RUNNER_EDITS = [(
    '''                self.emit(
                    {
                        "type": "response.listen",
                        "session_id": session.session_id,
                        "epoch": session.epoch,
                        "reason": "silence_or_noise",
                    }
                )
                await self._maybe_commit_vad_turn(vad_result)''',
    '''                # No public event per silent append: VAD edges and
                # explicit commit/Judge decisions retain their own events.
                await self._maybe_commit_vad_turn(vad_result)''',
)]

EVENT_EDITS = [(
    '''        if has_text:
            _append_response_transcript(state, response_id, cast("str", text))
        # Keep the audio.delta + transcript.delta pair invariant''',
    '''        # The engine can emit text inside its audio-capable internal event
        # even for a text-only response. Project the actual response modality,
        # not model capability or the (possibly hot-updated) session modality.
        projection = _response_state(state, response_id)
        if projection is not None and not projection.audio_part_added and not has_audio_delta:
            if has_text:
                events.extend(_project(state, {**event, "type": "response.text.delta", "delta": text}))
            if event.get("end_of_turn") is True:
                events.extend(_project(state, {**event, "type": "response.done", "status": "completed",
                    "status_details": {"type": "completed", "reason": event.get("finish_reason") or "stop"}}))
            return events
        if has_text:
            _append_response_transcript(state, response_id, cast("str", text))
        # Keep the audio.delta + transcript.delta pair invariant''',
)]


def patch():
    edit(RUNNER, RUNNER_EDITS)
    edit(EVENTS, EVENT_EDITS)


if __name__ == "__main__":
    patch()
