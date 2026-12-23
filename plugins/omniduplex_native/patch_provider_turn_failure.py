"""Keep known external turn failures scoped to their owning Cascade request."""
from omniduplex_native.patch_streaming_asr import edit

MODEL = "vllm_omni.engine.duplex.session.model_channel"
RUNNER = "vllm_omni.engine.duplex.session.runner"

MODEL_EDITS = [
    ('''        except Exception as exc:
            logger.exception("Failed to append duplex runtime input: %s", exc)
            self.send_runtime_error("runtime_append_failed", exc)
''',
     '''        except Exception as exc:
            from omniduplex_native.provider_turn_failure import TurnFailure
            if isinstance(exc, TurnFailure):
                if expected_epoch is not None and session.epoch != expected_epoch:
                    return True, False
                return True, exc
            logger.exception("Failed to append duplex runtime input: %s", exc)
            self.send_runtime_error("runtime_append_failed", exc)
'''),
]

RUNNER_EDITS = [
    ('''        if reason.partition(":")[0] == CONTEXT_LENGTH_EXCEEDED:
            code = CONTEXT_LENGTH_EXCEEDED
            self._emit_error(code, reason)
''',
     '''        from omniduplex_native.provider_turn_failure import TurnFailure, stage_failure
        turn_failure = exc if isinstance(exc, TurnFailure) else stage_failure(reason)
        recoverable = turn_failure is not None and not session.capabilities.supports_core_resumable_request
        if recoverable:
            # Do not let a stale API output fail a different active response.
            if not isinstance(request_id, str) or (
                request_id != session.active_request_id and not session.is_draining_request(request_id)
            ):
                return
            code = turn_failure.code
            self._emit_error(code, str(turn_failure))
        elif reason.partition(":")[0] == CONTEXT_LENGTH_EXCEEDED:
            code = CONTEXT_LENGTH_EXCEEDED
            self._emit_error(code, reason)
'''),
    ('''            session.end_response(commit_text=False)
            session.release_zero_audio_response(response_id)
''',
     '''            if recoverable:
                session.end_response(commit_text=False, seal_status="failed")
            else:
                session.end_response(commit_text=False)
            session.release_zero_audio_response(response_id)
            if recoverable and not self._retire_pending_function_output():
                return
'''),
]


def patch():
    edit(MODEL, MODEL_EDITS)
    edit(RUNNER, RUNNER_EDITS)
