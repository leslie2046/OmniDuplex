"""Common pinned Native duplex session/output behavior for supported pipelines."""
import ast
from importlib.util import find_spec
from pathlib import Path

# The deployed shared wire and listen-only behaviors are unchanged.
EDITS = {'engine/duplex/session/runner.py': [('            and session.capabilities.allows_video_without_audio()\n'
                                      '            and not '
                                      'session.capabilities.supports_concurrent_turn_requests\n'
                                      '            and self._defer_commit_behind_active_response(',
                                      '            and session.capabilities.allows_video_without_audio()\n'
                                      '            and (not '
                                      'session.capabilities.supports_concurrent_turn_requests\n'
                                      '                 or session.config.overlap_policy == '
                                      'DuplexOverlapPolicy.LISTEN_ONLY.value)\n'
                                      '            and self._defer_commit_behind_active_response(')],
 'engine/duplex/session/helpers.py': [('    return session.capabilities.supports_concurrent_turn_requests '
                                       'and concurrent_turn_requests_released',
                                       '    if session.config.overlap_policy == "listen_only" and '
                                       'session.capabilities.supports_turn_commit_only:\n'
                                       '        return False\n'
                                       '    return session.capabilities.supports_concurrent_turn_requests '
                                       'and concurrent_turn_requests_released')],
 'engine/duplex/session/engine_session.py': [('        extra_body = self.config.extra_body\n'
                                              '        realtime_tools = '
                                              '_copy_list(extra_body.get("realtime_tools"))',
                                              '        extra_body = self.config.extra_body\n'
                                              '        # Publish only accepted, nonsecret TTS fields, not '
                                              'the complete runtime config.\n'
                                              '        tts_parameters = {key: self.runtime_config[key] for '
                                              'key in ("tts_speaker", "tts_language", "tts_instruct") if '
                                              'isinstance(self.runtime_config.get(key), str)}\n'
                                              '        if tts_parameters:\n'
                                              '            payload["tts_parameters"] = tts_parameters\n'
                                              '        realtime_tools = '
                                              '_copy_list(extra_body.get("realtime_tools"))')],
 'engine/duplex/realtime_events.py': [('    transcript_parts: list[str] = field(default_factory=list)\n',
                                       '    transcript_parts: list[str] = field(default_factory=list)\n'
                                       '    publish_text: bool = True\n'),
                                      ('        has_audio_modality = not isinstance(modalities, list) or '
                                       '"audio" in modalities',
                                       '        has_audio_modality = not isinstance(modalities, list) or '
                                       '"audio" in modalities\n'
                                       '        projection = _response_state(state, response_id)\n'
                                       '        if projection is not None:\n'
                                       '            projection.publish_text = not isinstance(modalities, '
                                       'list) or "text" in modalities'),
                                      ('    if event_type == "response.output_audio.delta":\n'
                                       '        response_id = event.get("response_id")\n'
                                       '        audio = event.get("audio", "")',
                                       '    if event_type == "response.output_audio.delta":\n'
                                       '        response_id = event.get("response_id")\n'
                                       '        projection = _response_state(state, response_id)\n'
                                       '        if projection is not None and not projection.publish_text:\n'
                                       '            event = {key: value for key, value in event.items() if '
                                       'key not in {"text", "transcript", "assistant_text"}}\n'
                                       '        audio = event.get("audio", "")'),
                                      ('    if event_type == "response.text.delta":\n'
                                       '        response_id = event.get("response_id")\n'
                                       '        text = event.get("delta", "")\n'
                                       '        projection = _response_state(state, response_id)',
                                       '    if event_type == "response.text.delta":\n'
                                       '        response_id = event.get("response_id")\n'
                                       '        text = event.get("delta", "")\n'
                                       '        projection = _response_state(state, response_id)\n'
                                       '        if projection is not None and not projection.publish_text:\n'
                                       '            return []'),
                                      ('    if event_type == "response.done":\n'
                                       '        response_id = event.get("response_id")\n'
                                       '        status = cast("str", event.get("status"))',
                                       '    if event_type == "response.done":\n'
                                       '        response_id = event.get("response_id")\n'
                                       '        projection = _response_state(state, response_id)\n'
                                       '        if projection is not None and not projection.publish_text:\n'
                                       '            event = {key: value for key, value in event.items() if '
                                       'key not in {"text", "transcript", "assistant_text"}}\n'
                                       '        status = cast("str", event.get("status"))')]}

# Capture the exact stage sampling configured during the accepted update. This
# is optional for other plugins and never changes the actual sampling request.
EDITS["engine/duplex/session/control.py"] = [(
    '            self._ctx.plugin.configure_sampling_params(\n'
    '                runtime_config=dict(candidate_runtime_config),\n'
    '                defaults=tuple(self._ctx.stage_port.sampling_defaults()),\n'
    '            )',
    '            configured_sampling = self._ctx.plugin.configure_sampling_params(\n'
    '                runtime_config=dict(candidate_runtime_config),\n'
    '                defaults=tuple(self._ctx.stage_port.sampling_defaults()),\n'
    '            )\n'
    '            capture_sampling = getattr(self._ctx.plugin, "capture_session_sampling", None)\n'
    '            if callable(capture_sampling):\n'
    '                capture_sampling(candidate_runtime_config, configured_sampling)',
)]
EDITS["engine/duplex/session/engine_session.py"].append((
    '        return payload\n',
    '        temperature = self.runtime_config.get("_omniduplex_local_temperature_readback")\n'
    '        if type(temperature) in (int, float) and 0 <= temperature <= 2:\n'
    '            payload["temperature"] = temperature\n'
    '        return payload\n',
))

# The first session.updated is projected from session.created on the usual
# autostart=0 handshake. Capture before that initial acknowledgement too.
EDITS["engine/duplex/session/runner.py"].append((
    '        self.emit({"type": "session.created", "session": session.as_public_dict()})',
    '        capture_sampling = getattr(getattr(self, "plugin", None), "capture_session_sampling", None)\n'
    '        if callable(capture_sampling):\n'
    '            try:\n'
    '                runtime = dict(session.runtime_config)\n'
    '                configured = self.plugin.configure_sampling_params(\n'
    '                    runtime_config=dict(runtime), defaults=tuple(self.stage_port.sampling_defaults()))\n'
    '                capture_sampling(runtime, configured)\n'
    '                session.replace_runtime_config(runtime)\n'
    '            except Exception:\n'
    '                # Observation only; do not alter admission when sampling cannot be read.\n'
    '                pass\n'
    '        self.emit({"type": "session.created", "session": session.as_public_dict()})',
))

# Carry the committed user item IDs to the Cascade plugin on typed turns.
# The marker distinguishes a new typed input from tool-result continuation.
EDITS["engine/duplex/session/runner.py"].append((
    '            await self._start_append(\n'
    '                {"type": "conversation"},\n'
    '                final=True,\n'
    '                precreate_response=True,\n'
    '                unanswered_source_ids=unanswered_source_ids,',
    '            payload = {"type": "conversation"}\n'
    '            if self.plugin.plugin_id == "omniduplex_cascade":\n'
    '                payload["_cascade_typed_sources"] = unanswered_source_ids\n'
    '            await self._start_append(\n'
    '                payload,\n'
    '                final=True,\n'
    '                precreate_response=True,\n'
    '                unanswered_source_ids=unanswered_source_ids,',
))

def apply(root):
    updated = {}
    for relative, pairs in EDITS.items():
        path = root / relative
        source = path.read_text()
        for old,new in pairs:
            if source.count(new) == 1:
                continue
            if source.count(old) != 1:
                raise RuntimeError(f"Unexpected upstream Native session source: {relative}: {old[:90]}")
            source = source.replace(old,new,1)
        ast.parse(source, filename=str(path))
        updated[path]=source
    for path,source in updated.items():
        path.write_text(source)


if __name__ == "__main__":
    spec = find_spec("vllm_omni")
    if spec is None or not spec.origin:
        raise SystemExit("vllm_omni not installed")
    apply(Path(spec.origin).parent)
    print("Native shared session and output patch applied")
