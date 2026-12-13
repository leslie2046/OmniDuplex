"""Guarded parity patch for the pinned AURA plugin, after options/text patches."""
import ast
from importlib.util import find_spec
from pathlib import Path

BASE = "model_executor/models/aura_omni/duplex/"
EDITS = {
    "engine/duplex/session/engine_session.py": [
        ('        extra_body = self.config.extra_body\n        realtime_tools = _copy_list(extra_body.get("realtime_tools"))',
         '        extra_body = self.config.extra_body\n        # Publish only accepted, nonsecret TTS fields, not the complete runtime config.\n        tts_parameters = {key: self.runtime_config[key] for key in ("tts_speaker", "tts_language", "tts_instruct") if isinstance(self.runtime_config.get(key), str)}\n        if tts_parameters:\n            payload["tts_parameters"] = tts_parameters\n        realtime_tools = _copy_list(extra_body.get("realtime_tools"))'),
    ],
    "engine/duplex/realtime_events.py": [
        ('    transcript_parts: list[str] = field(default_factory=list)\n',
         '    transcript_parts: list[str] = field(default_factory=list)\n    publish_text: bool = True\n'),
        ('        has_audio_modality = not isinstance(modalities, list) or "audio" in modalities',
         '        has_audio_modality = not isinstance(modalities, list) or "audio" in modalities\n        projection = _response_state(state, response_id)\n        if projection is not None:\n            projection.publish_text = not isinstance(modalities, list) or "text" in modalities'),
        ('    if event_type == "response.output_audio.delta":\n        response_id = event.get("response_id")\n        audio = event.get("audio", "")',
         '    if event_type == "response.output_audio.delta":\n        response_id = event.get("response_id")\n        projection = _response_state(state, response_id)\n        if projection is not None and not projection.publish_text:\n            event = {key: value for key, value in event.items() if key not in {"text", "transcript", "assistant_text"}}\n        audio = event.get("audio", "")'),
        ('    if event_type == "response.text.delta":\n        response_id = event.get("response_id")\n        text = event.get("delta", "")\n        projection = _response_state(state, response_id)',
         '    if event_type == "response.text.delta":\n        response_id = event.get("response_id")\n        text = event.get("delta", "")\n        projection = _response_state(state, response_id)\n        if projection is not None and not projection.publish_text:\n            return []'),
        ('    if event_type == "response.done":\n        response_id = event.get("response_id")\n        status = cast("str", event.get("status"))',
         '    if event_type == "response.done":\n        response_id = event.get("response_id")\n        projection = _response_state(state, response_id)\n        if projection is not None and not projection.publish_text:\n            event = {key: value for key, value in event.items() if key not in {"text", "transcript", "assistant_text"}}\n        status = cast("str", event.get("status"))'),
    ],
    BASE + "capabilities.py": [
        ('        # Video required, audio optional (vision-only / silent+frames legal).\n        required_input_modalities=frozenset({"video"}),\n        optional_input_modalities=frozenset({"audio"}),',
         '        # At least one input is required by validate_append_modalities; camera is optional.\n        required_input_modalities=frozenset(),\n        optional_input_modalities=frozenset({"audio", "video"}),'),
    ],
    BASE + "plugin.py": [
        ('        self.data_plane._requests.setdefault(request_id, _AuraRequestState()).audio_output = runtime_config.get("aura_audio_output", True)',
         '        state = self.data_plane._requests.setdefault(request_id, _AuraRequestState())\n        state.modalities = tuple(session_config.get("modalities") or ("text", "audio"))\n        state.audio_output = "audio" in state.modalities\n        state.allow_tool_calls = bool(runtime_config.get("aura_tools"))'),
        ('        self._staged_tool_history[request_id] = (fence.session_id, outputs, rounds > _NATIVE_MAX_TOOL_ROUNDS)',
         '        limit = int(runtime_config.get("aura_max_tool_rounds", _NATIVE_MAX_TOOL_ROUNDS))\n        at_limit = rounds >= limit\n        state = self.data_plane._requests.setdefault(request_id, _AuraRequestState())\n        state.allow_tool_calls = not at_limit and bool(runtime_config.get("aura_tools"))\n        self._staged_tool_history[request_id] = (fence.session_id, outputs, at_limit)'),
        ('        tools = runtime_config.get("aura_tools")\n        if tools:\n            additional_information["aura_tools"] = tools\n        for key in _TTS_EXTRA_KEYS:\n            if key in additional_information:\n                continue\n            value = runtime_config.get(key)\n            if value is not None:\n                additional_information[key] = value\n        asr_prompt = (',
         '        tools = runtime_config.get("aura_tools")\n        if tools and not at_limit:\n            additional_information["aura_tools"] = tools\n        for key in _TTS_EXTRA_KEYS:\n            if key in additional_information:\n                continue\n            value = runtime_config.get(key)\n            if value is not None:\n                additional_information[key] = value\n        asr_prompt = ('),
        ('    def project_intermediate_output(\n',
         '    def observe_stage_timing(self, stage_id, output, req_state, pool):\n        from omniduplex_native.aura_timing import observe\n        observe(self, stage_id, output, req_state, pool)\n\n    def observe_raw_stage_terminal(self, stage_id, eco, req_state):\n        from omniduplex_native.aura_timing import observe_raw\n        observe_raw(self, stage_id, eco, req_state)\n\n    def project_intermediate_output(\n'),
    ],
    BASE + "data_plane.py": [
        ('from dataclasses import dataclass, field\n',
         'from dataclasses import dataclass, field\nimport time\nfrom omniduplex_native.stage_timing import StageTiming\nfrom omniduplex_native.aura_timing import snapshot, retire\n'),
        ('    audio_output: bool = True\n',
         '    audio_output: bool = True\n    modalities: tuple[str, ...] = ("text", "audio")\n    allow_tool_calls: bool = True\n    timing: StageTiming = field(default_factory=StageTiming)\n    started_perf: float = field(default_factory=time.perf_counter)\n    started_ns: int = field(default_factory=time.time_ns)\n'),
        ('        self._requests.pop(request_id, None)\n        self._closed.add(request_id)',
         '        state = self._requests.pop(request_id, None)\n        self._closed.add(request_id)\n        if state is not None:\n            outcome = "listen" if state.silent else "completed" if state.terminal else "retired"\n            retire(state, request_id, self._stages, outcome)'),
        ('        if active_request_id is not None:\n            self._requests.pop(active_request_id, None)\n        for request_id in list(self._requests):\n            if duplex_resource_request_belongs_to_session(request_id, session_id):\n                self._requests.pop(request_id, None)',
         '        for request_id in list(self._requests):\n            if request_id == active_request_id or duplex_resource_request_belongs_to_session(request_id, session_id):\n                state = self._requests.pop(request_id, None)\n                retire(state, request_id, self._stages, "session_closed")'),
        ('            payload = dict(fields)\n            if model_turn_id is not None:',
         '            payload = dict(fields)\n            payload["stage_metrics"] = snapshot(state, request_id, self._stages)\n            if model_turn_id is not None:'),
        ('                if isinstance(call.get("call_id"), str) and call["call_id"] not in state.emitted_tool_call_ids',
         '                if state.allow_tool_calls and isinstance(call.get("call_id"), str) and call["call_id"] not in state.emitted_tool_call_ids'),
    ],
}


def apply(root):
    updated = {}
    for relative, edits in EDITS.items():
        path = root / relative
        source = path.read_text()
        for old, new in edits:
            if source.count(new) == 1:
                continue
            if source.count(old) != 1:
                raise RuntimeError(f"Unexpected upstream AURA parity source: {relative}: {old[:90]}")
            source = source.replace(old, new, 1)
        ast.parse(source, filename=str(path))
        updated[path] = source
    for path, source in updated.items():
        path.write_text(source)


if __name__ == "__main__":
    spec = find_spec("vllm_omni")
    if spec is None or not spec.origin:
        raise SystemExit("vllm_omni not installed")
    apply(Path(spec.origin).parent)
    print("Native AURA capability, tool and timing parity patch applied")
