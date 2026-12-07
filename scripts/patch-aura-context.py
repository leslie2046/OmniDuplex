#!/usr/bin/env python3
"""Apply conservative history policy to pinned AURA v2; compatible with text patch."""
import importlib.util
from pathlib import Path
root = Path(importlib.util.find_spec("vllm_omni").origin).parent
marker = "OMNIDUPLEX_CONTEXT_V1"
changes = {
    "model_executor/models/aura_omni/duplex/history.py": [
        ("_MAX_VIDEO_ROUNDS = 45", "_MAX_VIDEO_ROUNDS = 8"),
        ("_VIDEO_ROUNDS_TO_REMOVE = 30", "_VIDEO_ROUNDS_TO_REMOVE = 4"),
        ("_MAX_CONVERSATION_ROUNDS = 999", "_MAX_CONVERSATION_ROUNDS = 30"),
        ("        if remove > 0:\n            self.messages = self.messages[remove:]", "        if remove > 0:\n            self.messages = self.messages[remove:]\n        # OMNIDUPLEX_CONTEXT_V1: additional conservative character budget.\n        # Drop complete oldest user-led groups, never split a tool sequence.\n        # This is not a token limit; video token expansion and tools are separate.\n        while sum(len(str(m.get(\"content\") or \"\")) for m in self.messages) > 6000:\n            boundaries = [i for i, m in enumerate(self.messages)\n                          if m.get(\"role\") == \"user\"]\n            if len(boundaries) < 2:\n                break\n            del self.messages[:boundaries[1]]"),
    ],
    "model_executor/stage_input_processors/aura_omni.py": [
        ("            history_prefix = history.render_prefix(think_prefix=bool(additional_info.get(\"aura_two_token\")))", "            history_prefix = history.render_prefix(think_prefix=bool(additional_info.get(\"aura_two_token\")))\n            # OMNIDUPLEX_CONTEXT_V1: real retained history counts, not token estimates.\n            logger.info(\n                \"AURA_CONTEXT session=%s history_messages=%d history_chars=%d retained_video_clips=%d pending_video=%d\",\n                session_id, len(history.messages), len(history_prefix),\n                len(history.retained_videos()), int(current_video is not None),\n            )"),
    ],
}
pending = []
for relative, edits in changes.items():
    path = root / relative
    original = path.read_text()
    if marker in original:
        print("Already patched:", relative)
        continue
    updated = original
    for old, new in edits:
        if updated.count(old) != 1:
            raise SystemExit("Unexpected source; refusing patch: " + relative + " / " + old[:70])
        updated = updated.replace(old, new, 1)
    compile(updated, str(path), "exec")
    pending.append((path, original, updated))
for path, original, updated in pending:
    backup = path.with_name(path.name + ".omniduplex-context.bak")
    if not backup.exists():
        backup.write_text(original)
    path.write_text(updated)
    print("Patched:", path)
print("Context policy patch complete")
