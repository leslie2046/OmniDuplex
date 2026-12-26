"""Small pinned-upstream AURA session parity patch; fail closed on source drift."""
import ast
from importlib.util import find_spec
from pathlib import Path

BASE = "model_executor/models/aura_omni/duplex/"
EDITS = {
    BASE + "plugin.py": [
        ('        del runtime_config\n        configured = list(defaults)',
         '        from omniduplex_native.aura_options import SAMPLING_KEYS\n        configured = list(defaults)'),
        ('            configured[aura] = stage1',
         '            for key in SAMPLING_KEYS:\n                if runtime_config.get(key) is not None:\n                    setattr(stage1, key, runtime_config[key])\n            configured[aura] = stage1'),
        ('        public_payload = {key: value for key, value in payload.items() if not str(key).startswith("_")}',
         '        self.data_plane._requests.setdefault(request_id, _AuraRequestState()).audio_output = runtime_config.get("aura_audio_output", True)\n        public_payload = {key: value for key, value in payload.items() if not str(key).startswith("_")}'),
        ('    AuraDataPlaneSession,\n)', '    AuraDataPlaneSession,\n    _RequestState as _AuraRequestState,\n)'),
        ('            "aura_two_token": two_token,\n', '            "aura_two_token": two_token,\n            "aura_history_turns": runtime_config.get("aura_history_turns"),\n'),
        ('            history.messages.append({"role": "user", "content": _TOOL_FOLLOWUP_NUDGE, "video": None})',
         '            history.messages.append({"role": "user", "content": _TOOL_FOLLOWUP_NUDGE, "video": None, "aura_tool_nudge": True})'),
        ('    def plan_partial_stage_output(\n',
         '    def prewarms_downstream_stages(self, request_id: str) -> bool:\n        state = self.data_plane._requests.get(request_id)\n        return state is None or state.audio_output\n\n    def plan_partial_stage_output(\n'),
        ('        return plan_partial_stage_output(\n            orchestrator, stage_id, replica_id, output, req_state, aura_stage_id=self.stages.aura\n        )',
         '        if not self.prewarms_downstream_stages(req_state.request_id):\n            return None\n        return plan_partial_stage_output(\n            orchestrator, stage_id, replica_id, output, req_state, aura_stage_id=self.stages.aura\n        )'),
        ('        if spoken is not None:\n            return None',
         '        if spoken is not None:\n            from vllm_omni.model_executor.stage_input_processors.aura_omni import _speech_text\n            if not _speech_text(spoken):\n                return DuplexOutputDecision(action=DuplexOutputAction.DIRECT_RESPONSE)\n            return None if self.prewarms_downstream_stages(str(getattr(output, "request_id", ""))) else DuplexOutputDecision(action=DuplexOutputAction.DIRECT_RESPONSE)'),
        ('        if token_ids and respond_id is not None and token_ids[0] == respond_id:\n            return None',
         '        if token_ids and respond_id is not None and token_ids[0] == respond_id:\n            return None if self.prewarms_downstream_stages(str(getattr(output, "request_id", ""))) else DuplexOutputDecision(action=DuplexOutputAction.DIRECT_RESPONSE)'),
        ('        if not is_silent:\n            return None',
         '        if not is_silent:\n            return None if self.prewarms_downstream_stages(str(getattr(output, "request_id", ""))) else DuplexOutputDecision(action=DuplexOutputAction.DIRECT_RESPONSE)'),
        ('        return runtime\n\n    def runtime_config_for_update', '        from omniduplex_native.aura_options import validated_options\n        runtime.update(validated_options(config))\n        return runtime\n\n    def runtime_config_for_update'),
        ('        return updated\n\n    def data_plane_context', '        from omniduplex_native.aura_options import validated_options\n        updated.update(validated_options(config))\n        return updated\n\n    def data_plane_context'),
    ],
    BASE + "data_plane.py": [
        ('    audio_offset: int = 0\n', '    audio_offset: int = 0\n    audio_output: bool = True\n'),
        ('aura_tool_call_ends_turn=not speech and index == len(calls) - 1,','aura_tool_call_ends_turn=(not speech or not state.audio_output) and index == len(calls) - 1,'),
        ('            elif not _speech_text(state.text_sent):','            elif not state.audio_output or not _speech_text(state.text_sent):'),
        ('        if audio is not None and not state.silent:', '        if audio is not None and not state.silent and state.audio_output:'),
        ('        if finished and is_final_audio_stage and not state.terminal:', '        if finished and (is_final_audio_stage or (stage_id == self._stages.aura and not state.audio_output)) and not state.terminal:'),
    ],
    "engine/duplex/session/runner.py": [
        ('            and session.capabilities.allows_video_without_audio()\n            and not session.capabilities.supports_concurrent_turn_requests\n            and self._defer_commit_behind_active_response(',
         '            and session.capabilities.allows_video_without_audio()\n            and (not session.capabilities.supports_concurrent_turn_requests\n                 or session.config.overlap_policy == DuplexOverlapPolicy.LISTEN_ONLY.value)\n            and self._defer_commit_behind_active_response('),
    ],
    "engine/duplex/session/helpers.py": [
        ('    return session.capabilities.supports_concurrent_turn_requests and concurrent_turn_requests_released',
         '    if session.config.overlap_policy == "listen_only" and session.capabilities.supports_turn_commit_only:\n        return False\n    return session.capabilities.supports_concurrent_turn_requests and concurrent_turn_requests_released'),
    ],
    "model_executor/stage_input_processors/aura_omni.py": [
        # The display/history path uses _spoken_text and keeps the original.
        # Incremental input is filtered by TextStream, including split markup.
        ('def _speech_text(text: str) -> str:', 'def _speech_text(text: str, *, incremental: bool = False) -> str:'),
        ('    return _strip_box_tokens_for_speech(spoken).strip()',
         '    from omniduplex_native.tts_text import spoken_text\n    source = _strip_box_tokens_for_speech(spoken).strip()\n    return source if incremental else spoken_text(source)'),
        ('        pass_token_ids = _first_bool(additional_info.get("tts_pass_token_ids"), False)',
         '        pass_token_ids = text == raw_text and _first_bool(additional_info.get("tts_pass_token_ids"), False)'),
        ('            history = get_or_create_session_history(session_id)\n            current_video',
         '            history = get_or_create_session_history(session_id)\n            from omniduplex_native.aura_options import trim_history\n            trim_history(history, _first_value(additional_info.get("aura_history_turns"), None), followup=tool_followup)\n            current_video'),
    ],
}


def apply(root):
    updated = {}
    for relative, edits in EDITS.items():
        path = root / relative
        source = path.read_text()
        for old, new in edits:
            count = 2 if old == '            "aura_two_token": two_token,\n' else 1
            if source.count(new) == count:
                continue
            if source.count(old) != count:
                raise RuntimeError(f"Unexpected upstream AURA source: {relative}: {old[:80]}")
            source = source.replace(old, new)
        ast.parse(source, filename=str(path))
        updated[path] = source
    for path, source in updated.items():
        path.write_text(source)


if __name__ == "__main__":
    spec = find_spec("vllm_omni")
    if spec is None or not spec.origin:
        raise SystemExit("vllm_omni not installed")
    apply(Path(spec.origin).parent)
    print("Native AURA session parity patch applied")
