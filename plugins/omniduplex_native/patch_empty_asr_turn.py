"""Retire successful empty ASR turns without failing the Native append chain."""
from omniduplex_native.patch_streaming_asr import edit

ATTEMPT = "vllm_omni.engine.duplex.session.append_task"
RUNNER = "vllm_omni.engine.duplex.session.runner"

ATTEMPT_EDITS = [
    ("    unanswered_source_ids: tuple[int, ...] = ()\n",
     "    unanswered_source_ids: tuple[int, ...] = ()\n"
     "    owned_precreated_response_id: str | None = None\n"),
    ("            if append_ok:\n                model_state.context_locked = True\n",
     """            from omniduplex_native.api_asr_observation import EMPTY_ASR_TURN
            if emitted_response is EMPTY_ASR_TURN:
                if self.pcm_reservation is not None and self.pcm_reservation.active:
                    self.pcm_reservation.commit()
                    session.release_input_bytes(self.pcm_reservation.byte_count)
                self.discard_retained_audio()
                if (not self.ctx.run.closing and session.state == DuplexSessionState.OPEN
                        and session.epoch == self.epoch):
                    item_id = self.payload.get("realtime_item_id")
                    # Item IDs can be reused; only retire the original audio
                    # part and never erase a transcript from another request.
                    if (isinstance(item_id, str) and self.input_audio_part is not None
                            and session.input_audio_part(item_id) is self.input_audio_part
                            and "transcript" not in self.input_audio_part):
                        session.delete_history_item(item_id)
                    owned_request = self.owns_request and session.clear_request(self.request_id)
                    response_id = self.owned_precreated_response_id
                    if response_id is not None and response_id == session.active_response_id:
                        # Complete only an already announced empty placeholder,
                        # not an older audible response. No text/audio was sent.
                        session.end_response(commit_text=False, preserve_request=True, seal_status="cancelled")
                        if model_state.explicit_response_create_id == response_id:
                            model_state.explicit_response_create_id = None
                        settle_response_runtime(
                            self.ctx.plugin, session, committed=False, response_id=response_id, release_owner=True
                        )
                        self.out.emit({
                            "type": "response.done", "session_id": session.session_id,
                            "response_id": response_id, "epoch": session.epoch,
                            "committed": False, "status": "cancelled",
                            "status_details": {"type": "cancelled", "reason": "no_utterance"},
                            "playback": session.playback.as_dict(),
                        })
                    elif owned_request and self.final and session.active_response_id is None:
                        # Mirror the existing terminal no-response path, without
                        # changing the turn state of another playing reply.
                        self.out.emit_events([session.signal_turn(DuplexTurnEventType.USER_STARTED.value)])
                # This append consumed its input normally. A queued or future
                # valid turn must not inherit a failed predecessor.
                return True
            if append_ok:
                model_state.context_locked = True
"""),
]

RUNNER_EDITS = [
    ("        if precreate_response and session.active_response_id is None:\n"
     "            response_id = session.begin_response(turn_id=append_turn_id)\n",
     "        owned_precreated_response_id = None\n"
     "        if precreate_response and session.active_response_id is None:\n"
     "            response_id = session.begin_response(turn_id=append_turn_id)\n"
     "            owned_precreated_response_id = response_id\n"),
    ("            precreated_response_id=session.active_response_id if precreate_response else None,\n",
     "            precreated_response_id=session.active_response_id if precreate_response else None,\n"
     "            owned_precreated_response_id=owned_precreated_response_id,\n"),
]


def patch():
    edit(ATTEMPT, ATTEMPT_EDITS)
    edit(RUNNER, RUNNER_EDITS)
