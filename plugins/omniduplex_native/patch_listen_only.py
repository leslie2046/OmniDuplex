"""Build-time compatibility patch for pinned vLLM-Omni.
Keep native turn detection active with listen_only; retain and defer overlapping
commits until the prior response/playback ends. Fail closed on upstream drift.
"""
import ast
from importlib.util import find_spec
from pathlib import Path

EDITS = {
  "engine/duplex/turn_detection.py": [
    [
      "        if turn_detection.get(\"interrupt_response\", True) is not True:\n            return (\n                f\"{field}.interrupt_response=false is unsupported; use turn_detection=null for model-owned listen/speak\"\n            )\n    desired_policy = \"barge_in_on_speech\" if turn_detection is not None else \"listen_only\"",
      "        if not isinstance(turn_detection.get(\"interrupt_response\", True), bool):\n            return f\"{field}.interrupt_response must be a boolean\"\n    desired_policy = (\n        \"barge_in_on_speech\"\n        if isinstance(turn_detection, dict) and turn_detection.get(\"interrupt_response\", True)\n        else \"listen_only\"\n    )"
    ],
    [
      "    def overlap_policy(self) -> str:\n        return \"barge_in_on_speech\"",
      "    def overlap_policy(self) -> str:\n        return \"barge_in_on_speech\" if self.interrupt_response else \"listen_only\""
    ]
  ],
  "engine/duplex/session/runner.py": [
    [
      "                and self.session.capabilities.allows_video_without_audio()\n                and not self.session.capabilities.supports_concurrent_turn_requests",
      "                and (\n                    self.session.capabilities.allows_video_without_audio()\n                    or (\n                        self.session.config.overlap_policy == DuplexOverlapPolicy.LISTEN_ONLY.value\n                        and not self._session_auto_responds()\n                    )\n                )\n                and not self.session.capabilities.supports_concurrent_turn_requests"
    ],
    [
      "            if commit_action is CommitAction.DEFER_ACTIVE_RESPONSE:",
      "            if (\n                commit_action is CommitAction.DEFER_ACTIVE_RESPONSE\n                or (\n                    not self._session_auto_responds()\n                    and session.config.overlap_policy == DuplexOverlapPolicy.LISTEN_ONLY.value\n                    and helpers.response_in_progress(self.session, self.tasks)\n                    and model_state.speech_since_commit\n                )\n            ):"
    ]
  ]
}

def apply(root):
    updated = {}
    for relative, pairs in EDITS.items():
        path = root / relative
        source = path.read_text()
        for old, new in pairs:
            if source.count(new) == 1:
                continue
            if source.count(old) != 1:
                raise RuntimeError(f"Unexpected upstream source: {relative}; rebase listen_only patch")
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
    print("Native listen_only compatibility patch applied")
