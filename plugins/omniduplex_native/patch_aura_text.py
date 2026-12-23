"""Add an explicit native text-turn path to the pinned AURA Plugin."""
import ast
from importlib.util import find_spec
from pathlib import Path

EDITS = {
    "engine/duplex/session/runner.py": [
        ('            await self._start_append(\n                {"type": "conversation"},\n                final=True,\n                precreate_response=True,\n                unanswered_source_ids=unanswered_source_ids,',
         '            payload = {"type": "conversation"}\n            if self.plugin.plugin_id == "aura":\n                payload["_omniduplex_aura_typed"] = unanswered_source_ids\n            elif self.plugin.plugin_id == "omniduplex_cascade":\n                payload["_cascade_typed_sources"] = unanswered_source_ids\n            await self._start_append(\n                payload,\n                final=True,\n                precreate_response=True,\n                unanswered_source_ids=unanswered_source_ids,'),
    ],
    "engine/duplex/session/model_channel.py": [
        ('            if stage_id == 0:\n                self._ctx.run.concurrent_turn_requests_released = False',
         '            if stage_id == 0 or (isinstance(payload, Mapping) and payload.get("_omniduplex_aura_typed")):\n                self._ctx.run.concurrent_turn_requests_released = False'),
    ],
    "model_executor/models/aura_omni/duplex/plugin.py": [
        ('        self._staged_tool_history: dict[str, tuple[str, tuple[str, ...], bool]] = {}',
         '        self._staged_tool_history: dict[str, tuple[str, tuple[str, ...], bool]] = {}\n        self._omniduplex_typed_history = {}'),
        ('    def input_stage_id(self, payload: object) -> int:\n        return self.stages.asr',
         '    def input_stage_id(self, payload: object) -> int:\n        if isinstance(payload, Mapping) and payload.get("_omniduplex_aura_typed"):\n            return self.stages.aura\n        return self.stages.asr'),
        ('        del session_config, seq, turn_seq, sampling_params', '        del seq, turn_seq, sampling_params'),
        ('        public_payload = {key: value for key, value in payload.items() if not str(key).startswith("_")}',
         '        if payload.get("_omniduplex_aura_typed"):\n            from omniduplex_native.aura_text import plan_typed_turn\n            return plan_typed_turn(self, request_id=request_id, fence=fence, session_config=session_config, runtime_config=runtime_config, payload=payload)\n        public_payload = {key: value for key, value in payload.items() if not str(key).startswith("_")}'),
        ('        staged = self._staged_tool_history.pop(request_id, None)',
         '        from omniduplex_native.aura_text import commit_typed_turn\n        if commit_typed_turn(self, request_id):\n            return\n        staged = self._staged_tool_history.pop(request_id, None)'),
    ],
}


def apply(root):
    for relative, pairs in EDITS.items():
        path = root / relative
        source = path.read_text()
        for old, new in pairs:
            if source.count(new) == 1:
                continue
            if source.count(old) != 1:
                raise RuntimeError(f"Unexpected upstream AURA text source: {relative}: {old[:80]}")
            source = source.replace(old, new, 1)
        ast.parse(source, filename=str(path))
        path.write_text(source)


if __name__ == "__main__":
    spec = find_spec("vllm_omni")
    if spec is None or not spec.origin:
        raise SystemExit("vllm_omni not installed")
    apply(Path(spec.origin).parent)
