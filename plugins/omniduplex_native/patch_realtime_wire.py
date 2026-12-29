"""Correct the pinned Realtime wire projection without changing turn ownership."""
from omniduplex_native.patch_streaming_asr import edit

RUNNER = "vllm_omni.engine.duplex.session.runner"
EVENTS = "vllm_omni.engine.duplex.realtime_events"
EMITTER = "vllm_omni.engine.duplex.session.emitter"

EMITTER_EDITS = [(
    "        self._ctx.manager.emit(self._ctx.session, events)\n",
    "        from omniduplex_native.overlap_wire import filter_overlap_silence\n"
    "        self._ctx.manager.emit(self._ctx.session, filter_overlap_silence(self, events))\n",
)]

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

EVENT_EDITS = [
    (
        """    return [
        ItemAdded(previous_item_id=previous_item_id, item=snapshot),
        ItemCreated(previous_item_id=previous_item_id, item=snapshot),
    ]""",
        """    return [ItemAdded(previous_item_id=previous_item_id, item=snapshot)]""",
    ),
    (
        '        return [ItemCreated(item=created_raw if isinstance(created_raw, Mapping) else {})]',
        '        return []  # A malformed internal Item must not publish a legacy alias.',
    ),
    (
        """    # vLLM-Omni does not expose a Realtime-specific quota budget; emit the
    # terminal event with an empty list so clients that sequence on it work.
    events.append(RateLimitsUpdated())""",
        """    # No Realtime quota budget: do not emit an empty rate-limit event.""",
    ),
    (
        """        if has_text:
            _append_response_transcript(state, response_id, cast("str", text))
""",
        """        # The engine can emit text inside its audio-capable internal event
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
""",
    ),
    (
        """        # Keep the audio.delta + transcript.delta pair invariant even for
        # text-less units so clients that treat the pair as unit-complete work.
        if has_text or has_audio_delta:""",
        """        # Audio packets are independently complete. Publish a transcript
        # delta only when new text exists.
        if has_text:""",
    ),
]


REASONING_CHANNEL_EDITS = [(
        '        if isinstance(model_result.get("error_code"), str):\n            self._fail_response_from_model_error(model_result)',
        '        from omniduplex_native.reasoning_display import CLAIM, emit_native\n'
        '        if CLAIM in model_result:\n            return close_reason, emit_native(self, model_result)\n'
        '        if isinstance(model_result.get("error_code"), str):\n            self._fail_response_from_model_error(model_result)',
    )]


def patch():
    edit(RUNNER, RUNNER_EDITS)
    edit(EVENTS, EVENT_EDITS)
    edit(EMITTER, EMITTER_EDITS)
    edit(RUNNER, [(
        '        elif isinstance(command, SignalTurn):\n',
        '        elif isinstance(command, SignalTurn):\n'
        '            if command.event == "omniduplex.speech":\n'
        '                from omniduplex_native.direct_speech import handle\n'
        '                await handle(self, command)\n'
        '                return\n',
    )])
    # Keep subtitles in the public projection, but leave the model's
    # ACK-backed assistant snapshot empty even when playback succeeds.
    edit("vllm_omni.engine.duplex.session.model_channel", REASONING_CHANNEL_EDITS + [(
        '        if isinstance(text, str) and text:\n            if target_id is not None:',
        '        if isinstance(text, str) and text and not model_result.get("direct_speech"):\n'
        '            if target_id is not None:',
    )])
    edit("vllm_omni.engine.duplex.session.engine_session", [(
        '            "playback_commit_policy": self.config.playback_commit_policy,',
        '            "playback_commit_policy": self.config.playback_commit_policy,\n'
        '            "_omniduplex_speech_v1": self.runtime_config.get("_speech_enabled") is True,',
    )])


if __name__ == "__main__":
    patch()
