"""Acknowledge live output updates that do not reconfigure the active response."""
from copy import copy
from re import fullmatch

from omniduplex_native.patch_streaming_asr import edit

ACK = "omniduplex_console_output_updates"
RUNTIME = "_console_output_updates"
METADATA_ID = "omniduplex_console_output_id"
OUTPUT_ONLY = "omniduplex_console_output_only"
TURN_ACK = "omniduplex_console_turn_detection"


def adopted_turn(control, public):
    """Attest live detector configuration after initial setup or successful commit.
    No model execution or lazy backend loading is implied.
    """
    session = control._ctx.session
    from omniduplex_native.api_resolver_prewarm import schedule
    # The managed runner prepares the selected streaming ASR socket after
    # this adopted update, including its own configuration lookup.
    buffer = getattr(getattr(control._ctx, "model_state", None), "audio_buffer", None)
    if getattr(buffer, "schedule_preconnect", None) is not None and control._config is not None:
        schedule(session, defer_streaming_asr=True)
    else:
        schedule(session)
    if session.runtime_config.get(RUNTIME) is not True:
        return
    config, detector = control._config, control._detector
    if config is None or detector is None or detector.config != config:
        return
    if config.type == "server_vad":
        silence = detector._vad.config.silence_duration_ms
        if silence == config.silence_duration_ms:
            public[TURN_ACK] = {"type": "server_vad", "silence_duration_ms": silence}
    elif config.type == "semantic_vad":
        candidate = detector._candidate_silence_ms
        maximum = detector._max_silence_ms
        threshold = detector._completion_threshold
        if candidate == detector._vad.config.silence_duration_ms:
            public[TURN_ACK] = {"type": "semantic_vad", "candidate_silence_ms": candidate,
                                "max_silence_ms": maximum, "completion_threshold": threshold}
_ALLOWED = {("text",), ("text", "audio")}


def apply_output_only(runner, payload, *, event_id):
    metadata = payload.get("metadata")
    if not isinstance(metadata, dict) or OUTPUT_ONLY not in metadata:
        return False
    session = runner.session
    modes = payload.get("modalities")
    request_id = metadata.get(METADATA_ID)
    if (runner.run.closing or session.runtime_config.get(RUNTIME) is not True
            or set(payload) - {"model", "modalities", "metadata"}
            or ("model" in payload and payload["model"] != session.config.model)
            or set(metadata) != {METADATA_ID, OUTPUT_ONLY} or metadata[OUTPUT_ONLY] is not True
            or not isinstance(request_id, str) or not fullmatch(r"pg-[a-f0-9-]{36}", request_id)
            or request_id != event_id or not isinstance(modes, list)
            or any(type(mode) is not str for mode in modes) or tuple(modes) not in _ALLOWED):
        runner._emit_error("invalid_output_update", "Output-only update rejected", event_id=event_id)
        return True
    # Do not use replace_config: it bumps user-config revision and invalidates
    # the current ASR/Judge probe, even though its settings have not changed.
    # The runner owns this operation; an active response already has its own
    # immutable config and Cascade data-plane modality snapshot.
    candidate = copy(session.config)
    candidate.modalities = list(modes)
    try:
        candidate = candidate.with_output_capabilities(session.capabilities)
    except ValueError:
        runner._emit_error("invalid_output_update", "Output modalities unavailable", event_id=event_id)
        return True
    if list(candidate.resolved_modalities) != modes:
        runner._emit_error("invalid_output_update", "Output modalities unavailable", event_id=event_id)
        return True
    public = session.as_public_dict()
    public["modalities"] = list(candidate.resolved_modalities)
    public["metadata"] = {METADATA_ID: request_id}
    session.config = candidate
    from omniduplex_native.api_resolver_prewarm import output_mode_changed
    output_mode_changed(session)
    runner.emit({"type": "session.updated", "session": public})
    return True


def patch():
    # The first Realtime session.update opens the session instead of calling
    # SessionControl.on_session_update. Start has just installed the detector;
    # the projector emits both session.created and the initial session.updated
    # from this snapshot. Never attest requested settings before initialization.
    edit("vllm_omni.engine.duplex.session.runner", [(
        '        self.emit({"type": "session.created", "session": session.as_public_dict()})\n',
        '        from omniduplex_native.patch_console_output_modes import adopted_turn\n'
        '        public = session.as_public_dict()\n'
        '        adopted_turn(self.control, public)\n'
        '        self.emit({"type": "session.created", "session": public})\n',
    )])
    edit("vllm_omni.engine.duplex.session.control", [(
        '            self._out.emit({"type": "session.updated", "session": public})\n        except Exception:',
        '            from omniduplex_native.patch_console_output_modes import adopted_turn\n'
        '            adopted_turn(self, public)\n'
        '            self._out.emit({"type": "session.updated", "session": public})\n        except Exception:',
    )])
    edit("vllm_omni.engine.duplex.session.engine_session", [(
        "        realtime_tool_choice = extra_body.get(\"realtime_tool_choice\")\n",
        """        from omniduplex_native.local_models import FIELD, public_models
        if models := public_models():
            payload[FIELD] = models
        from omniduplex_native.patch_console_output_modes import ACK, OUTPUT_ONLY, RUNTIME
        if self.runtime_config.get(RUNTIME) is True:
            payload[ACK] = True
            payload[OUTPUT_ONLY] = True
        realtime_tool_choice = extra_body.get("realtime_tool_choice")
""",
    )])


if __name__ == "__main__":
    patch()
