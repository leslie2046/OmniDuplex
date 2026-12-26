"""Pinned Native Cascade immediate interruption: ten real 32ms Silero frames."""
from omniduplex_native.patch_streaming_asr import edit

VAD = "vllm_omni.engine.duplex.vad"
TURN = "vllm_omni.engine.duplex.turn_detection"
RUNNER = "vllm_omni.engine.duplex.session.runner"

VAD_EDITS = [
    ("    silence_start_ms: int | None = None\n\n\n_T",
     "    silence_start_ms: int | None = None\n    frame_speech: tuple[bool, ...] = ()\n\n\n_T"),
    ("        max_probability = 0.0\n        contained_speech",
     "        max_probability = 0.0\n        frame_speech: list[bool] = []\n        contained_speech"),
    ("            max_probability = max(max_probability, probability)\n",
     "            max_probability = max(max_probability, probability)\n            frame_speech.append(probability >= self.config.threshold)\n"),
    ("contained_speech, self._speech_active, started, stopped, max_probability, start_ms, end_ms, silence_start_ms\n",
     "contained_speech, self._speech_active, started, stopped, max_probability, start_ms, end_ms, silence_start_ms, tuple(frame_speech)\n"),
]
TURN_EDITS = [
    ('    backend: str = "silero"\n', '    backend: str = "silero"\n    frame_speech: tuple[bool, ...] = ()\n'),
    ("                speech_probability=max(accumulated.speech_probability, result.speech_probability),\n",
     "                speech_probability=max(accumulated.speech_probability, result.speech_probability),\n                frame_speech=accumulated.frame_speech + result.frame_speech,\n"),
    # Only the sample steps used by Head's actual segments need private evidence.
    ("        result: StreamingVADResult = yield from self._vad.frame_steps(samples)\n        detected = TurnDetectionResult(\n",
     "        result: StreamingVADResult = yield from self._vad.frame_steps(samples)\n        detected = TurnDetectionResult(\n            frame_speech=result.frame_speech,\n"),
    ("            speech_probability=inner.speech_probability,\n",
     "            speech_probability=inner.speech_probability,\n            frame_speech=inner.frame_speech,\n"),
]
RUNNER_EDITS = [
    ("        self.memory = SessionMemoryRuntime(self.ctx, post=self._post_memory_event, wake=self._wake_memory)\n",
     "        from omniduplex_native.barge_gate import BargeGate\n        self._barge_gate = BargeGate()\n        self.memory = SessionMemoryRuntime(self.ctx, post=self._post_memory_event, wake=self._wake_memory)\n"),
    ("        # A clear starts a new turn: drop the detector's speech (and semantic\n",
     "        self._barge_gate.reset()\n        # A clear starts a new turn: drop the detector's speech (and semantic\n"),
    ("            if reset_detector:\n                self.control.reset_vad()\n",
     "            if reset_detector:\n                self._barge_gate.reset()\n                self.control.reset_vad()\n"),
    ("                await self._append_detected_audio(\n                    segment,",
     "                if client_force_listen:\n                    segment['_od_client_force_listen'] = True\n                else:\n                    segment.pop('_od_client_force_listen', None)\n                await self._append_detected_audio(\n                    segment,"),
    ("        new_epoch, old_playback = helpers.advance_barge_in_epoch(session)\n",
     "        self._barge_gate.reset()\n        new_epoch, old_playback = helpers.advance_barge_in_epoch(session)\n"),
    ("        if overlap_active:\n            decision = overlap_policy.decide(self.session, event, payload, auto_responds=auto_responds)\n",
     """        # Only the committed-turn Cascade path: never alter model-native
        # overlap, semantic interruption/listen-only, or explicit client cancel.
        gate = self._barge_gate
        manual = (overlap_policy.event_requests_barge_in(event) or bool(event.get("overlap_action"))
                  or bool(event.get("overlap")) or bool(event.get("_od_client_force_listen")))
        gated = (
            not auto_responds and session.capabilities.supports_turn_commit_only
            and session.capabilities.supports_barge_in
            and callable(getattr(model_state.audio_buffer, "discard_uncommitted_prefix", None))
            and session.config.overlap_policy == DuplexOverlapPolicy.BARGE_IN_ON_SPEECH.value
            and vad_result is not None and not manual
        )
        owner = None
        if gated and overlap_active:
            # A generation terminal may retain playback of the same response.
            response = session.active_response_id or (
                session.last_response_id if helpers.assistant_playback_active(session) else None
            )
            if response is not None:
                owner = (session.epoch, session.config_generation, response)
        qualified = gate.observe(vad_result.frame_speech, owner) if gated else False
        if not gated:
            gate.reset()
        if overlap_active:
            decision = overlap_policy.decide(self.session, event, payload, auto_responds=auto_responds)
            if gated:
                if not gate.saw_overlap and (vad_result.is_speech or gate.run) and owner is not None:
                    gate.saw_overlap = True
                    gate.overlap_owner = owner
                if qualified:
                    decision.update(action="barge_in", reason="qualified_overlap_speech",
                                    cancel_reason="turn_detected", buffer_audio=True)
                    gate.reset()
                elif vad_result.is_speech or gate.run or not vad_result.frame_speech:
                    # Preserve the actual leading high-probability frames
                    # (including a partial frame) in the existing charged PCM
                    # buffer. Do not submit it before a qualifying interruption.
                    if not model_state.audio_buffer.has_pending():
                        gate.prefix_only = not model_state.speech_since_commit
                    decision.update(action="listen", reason="awaiting_overlap_speech",
                                    buffer_audio=True, defer_runtime_append=True, force_listen=True)
                else:
                    # Silence before a confirmed onset must not accumulate
                    # indefinitely when microphone packets split Silero frames.
                    if gate.prefix_only and not model_state.speech_since_commit:
                        size = model_state.audio_buffer.discard_uncommitted_prefix()
                        session.release_input_bytes(size)
                        model_state.input_since_commit = False
                        gate.prefix_only = False
                    decision.update(action="drop", reason="silence_or_noise", buffer_audio=False)
"""),
    ("        command = Commit(final=True, create_response=vad_result.create_response)\n",
     """        short_overlap = (
            self._barge_gate.saw_overlap
            and self.session.config.overlap_policy == DuplexOverlapPolicy.BARGE_IN_ON_SPEECH.value
            and helpers.response_in_progress(self.session, self.tasks)
            and self._barge_gate.overlap_owner == (
                self.session.epoch, self.session.config_generation,
                self.session.active_response_id or (
                    self.session.last_response_id if helpers.assistant_playback_active(self.session) else None
                ),
            )
        )
        self._barge_gate.reset()
        command = Commit(final=True, create_response=vad_result.create_response)
"""),
    ("        if resolved.payload is not None:\n            await self._on_commit(resolved.payload)\n",
     """        if resolved.payload is not None:
            if short_overlap:
                self._discard_short_overlap_ack(
                    realtime_item_id=resolved.payload.get("realtime_item_id"),
                    event_id=resolved.payload.get("realtime_event_id"),
                )
                return
            await self._on_commit(resolved.payload)
"""),
]


def patch():
    edit(VAD, VAD_EDITS)
    edit(TURN, TURN_EDITS)
    edit(RUNNER, RUNNER_EDITS)


if __name__ == "__main__":
    patch()
