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
