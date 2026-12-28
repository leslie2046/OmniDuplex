"""Install the managed streaming hook on the pinned runner, after all other
runner patches. Only a ManagedCommitBuffer exposes the opt-in callbacks."""
from omniduplex_native.patch_streaming_asr import edit, module_path

RUNNER = "vllm_omni.engine.duplex.session.runner"
EVENTS = "vllm_omni.engine.duplex.realtime_events"
EVENT_TYPES = "vllm_omni.engine.duplex.events"
DELIVERY = "vllm_omni.engine.duplex.delivery"
MODEL = "vllm_omni.engine.duplex.session.model_channel"

RUNNER_EDITS = [
    (
        '        adopted_turn(self.control, public)\n        self.emit({"type": "session.created", "session": public})\n',
        '''        adopted_turn(self.control, public)
        # The initial Realtime update opens the runner; it does not go
        # through the subsequent SessionUpdate command branch. Prepare the
        # scope before publishing ready, without awaiting any provider I/O.
        preconnect = getattr(self.model_state.audio_buffer, "schedule_preconnect", None)
        if preconnect is not None and self.control._config is not None:
            preconnect(self)
        self.emit({"type": "session.created", "session": public})
''',
    ),
    (
        '        raw_audio_bytes = helpers.audio_payload_size_bytes(payload)\n        pending_before = model_state.audio_buffer.pending_byte_count\n',
        '''        # A managed stream may prepend actual bounded pre-onset audio,
        # retained locally but not yet charged or sent. All resulting bytes
        # participate in the normal admission and reservation accounting.
        managed_prefix = getattr(model_state.audio_buffer, "add_prefix", None)
        if managed_prefix is not None:
            payload = managed_prefix(self, payload, vad_result)
        raw_audio_bytes = helpers.audio_payload_size_bytes(payload)
        pending_before = model_state.audio_buffer.pending_byte_count
''',
    ),
    (
        '''                if pcm_reservation is not None:
                    pcm_reservation.rollback()
                # The audio is already in the commit buffer: an error, not a refusal.
''',
        '''                if pcm_reservation is not None:
                    pcm_reservation.rollback()
                invalidate = getattr(model_state.audio_buffer, "invalidate_streams", None)
                if invalidate is not None:
                    invalidate()
                # The audio is already in the commit buffer: an error, not a refusal.
''',
    ),
    (
        '''            if pcm_reservation is not None:
                pcm_reservation.commit()
            # A buffer can retain video while dropping an incomplete float PCM sample.
''',
        '''            if pcm_reservation is not None:
                pcm_reservation.commit()
            managed_accepted = getattr(model_state.audio_buffer, "accepted", None)
            if managed_accepted is not None:
                managed_accepted(self, projector, vad_result, payload)
            # A buffer can retain video while dropping an incomplete float PCM sample.
''',
    ),
    (
        '''            if not (has_vision and session.capabilities.allows_video_without_audio()):
                self.emit(
''',
        '''            if not (has_vision and session.capabilities.allows_video_without_audio()):
                remember_prefix = getattr(model_state.audio_buffer, "note_dropped_prefix", None)
                if remember_prefix is not None:
                    remember_prefix(self, payload, vad_result)
                self.emit(
''',
    ),
    (
        '''            if action == "drop":
                duration_ms = overlap_policy.input_audio_duration_ms(event, payload)
''',
        '''            if action == "drop":
                remember_prefix = getattr(model_state.audio_buffer, "note_dropped_prefix", None)
                if remember_prefix is not None:
                    remember_prefix(self, payload, vad_result)
                duration_ms = overlap_policy.input_audio_duration_ms(event, payload)
''',
    ),
    (
        '''                self._semantic_interrupt.invalidate()
                await self.control.on_session_update(payload, realtime_event_id=command.event_id)
''',
        '''                self._semantic_interrupt.invalidate()
                from omniduplex_native.asr_stream_binding import stream_identity
                prior_input = stream_identity(self)
                await self.control.on_session_update(payload, realtime_event_id=command.event_id)
                invalidate = getattr(self.model_state.audio_buffer, "invalidate_streams", None)
                if invalidate is not None and prior_input != stream_identity(self):
                    invalidate()
                preconnect = getattr(self.model_state.audio_buffer, "schedule_preconnect", None)
                if preconnect is not None:
                    preconnect(self)
''',
    ),
]

EVENT_EDITS = [
    (
        '    if event_type == "input.transcribed":\n',
        '''    if event_type == "input.transcribing":
        from omniduplex_native.asr_partial_event import project_partial
        return project_partial(event)
    if event_type == "input.transcribed":
''',
    ),
]

# The spawned engine's IPC discovers all RealtimeEvent subclasses exported
# by engine.duplex.events (process_engine._EVENT_TYPES). Register the same
# class in both processes, without importing any GPU/Worker dependencies.
TYPE_EDITS = [
    (
        "from vllm_omni.protocol.duplex.errors import REALTIME_ERROR_TYPES_BY_CODE\n",
        "from vllm_omni.protocol.duplex.errors import REALTIME_ERROR_TYPES_BY_CODE\n"
        "from omniduplex_native.asr_partial_event import InputTranscriptionPartial\n",
    ),
]

DELIVERY_EDITS = [
    (
        '''            reserved = self._bytes + size > self._max_bytes or (
                len(self._pending) - self._reserved_events >= self._max_events
            )
''',
        '''            # Provisional text is a replaceable snapshot, not a control
            # frame. Coalesce unsent snapshots for its input item on both
            # IPC sides and drop optional interim output under backpressure;
            # never fail a Realtime session because of a partial transcript.
            partial = event.type == "conversation.item.input_audio_transcription.partial"
            if partial:
                kept = deque()
                for previous in self._pending:
                    if previous.event.type == event.type and previous.event.item_id == event.item_id:
                        self._release(previous)
                    else:
                        kept.append(previous)
                self._pending = kept
                if (not getattr(event, "discarded", False) and (
                        self._bytes + size > self._max_bytes // 2
                        or len(self._pending) >= self._max_events // 2)):
                    return False
            reserved = self._bytes + size > self._max_bytes or (
                len(self._pending) - self._reserved_events >= self._max_events
            )
            if partial and reserved:
                return False
''',
    ),
]

MODEL_EDITS = [
    (
        '''        except (asyncio.CancelledError, DuplexInputCapacityError):
            raise
        except Exception as exc:
            from omniduplex_native.provider_turn_failure import TurnFailure
''',
        '''        except (asyncio.CancelledError, DuplexInputCapacityError):
            from omniduplex_native.asr_stream_binding import forget_item
            if isinstance(payload, dict):
                forget_item(self._ctx.model_state.audio_buffer, payload.get("realtime_item_id"), discarded=True)
            raise
        except Exception as exc:
            from omniduplex_native.asr_stream_binding import forget_item
            if isinstance(payload, dict):
                forget_item(self._ctx.model_state.audio_buffer, payload.get("realtime_item_id"), discarded=True)
            from omniduplex_native.provider_turn_failure import TurnFailure
''',
    ),
    (
        '''        if result is None:
            return True, False
        if expected_epoch is not None and session.epoch != expected_epoch:
            return True, False
        if streaming_text and isinstance(payload, dict):
''',
        '''        if result is None or (expected_epoch is not None and session.epoch != expected_epoch):
            from omniduplex_native.asr_stream_binding import forget_item
            if isinstance(payload, dict):
                forget_item(self._ctx.model_state.audio_buffer, payload.get("realtime_item_id"), discarded=True)
            return True, False
        if streaming_text and isinstance(payload, dict):
''',
    ),
]

# The close path always calls model_state.audio_buffer.clear(), which cancels
# live/reserved/inflight streams. Other explicit input clear/rollback paths
# call the same buffer methods. Do not invalidate ongoing user speech when
# the old assistant response's epoch changes after a qualified barge-in.


ASR_CLOSE_ANCHOR = "        await close_realtime_tts(self.session)\n"
ASR_CLOSE = """        shutdown_asr_pool = getattr(getattr(self.model_state, "audio_buffer", None), "shutdown_asr_pool", None)
        if shutdown_asr_pool is not None:
            await shutdown_asr_pool()
"""


def close_source(source):
    combined = ASR_CLOSE_ANCHOR + ASR_CLOSE
    if source.count(ASR_CLOSE_ANCHOR) != 4:
        raise RuntimeError("Unsupported Realtime ASR teardown boundary")
    if source.count(combined) == 4:
        return source
    if ASR_CLOSE in source:
        raise RuntimeError("Incomplete Realtime ASR teardown hooks")
    return source.replace(ASR_CLOSE_ANCHOR, combined)


def patch():
    edit(RUNNER, RUNNER_EDITS)
    edit(EVENTS, EVENT_EDITS)
    edit(EVENT_TYPES, TYPE_EDITS)
    edit(DELIVERY, DELIVERY_EDITS)
    edit(MODEL, MODEL_EDITS)
    path = module_path(RUNNER)
    source = close_source(path.read_text())
    compile(source, str(path), "exec")
    path.write_text(source)


if __name__ == "__main__":
    patch()
