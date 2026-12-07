#!/usr/bin/env python3
"""Enable actual typed user turns for pinned AURA v2 nightly ec4b3cb."""
import importlib.util
from pathlib import Path

root = Path(importlib.util.find_spec("vllm_omni").origin).parent
marker = "# OMNIDUPLEX_TYPED_TURNS_V1"
changes = {
"engine/duplex/session/runner.py": [
('''        if session.unanswered_user_items() and session.capabilities.supports_text_only_turn:
            unanswered_source_ids = session.pending_user_source_ids()
            session.reset_unanswered_user_items()
            await self._start_append(
                {"type": "conversation"},''',
'''        if session.unanswered_user_items() and session.capabilities.supports_text_only_turn:
            unanswered_source_ids = session.pending_user_source_ids()
            payload = {"type": "conversation"}
            # OMNIDUPLEX_TYPED_TURNS_V1
            if getattr(self.plugin, "supports_omniduplex_typed_turns", False):
                snapshot = session.history_snapshot()
                chunks = []
                for message, source_id in zip(snapshot.messages, snapshot.source_ids):
                    if source_id not in unanswered_source_ids or message.get("role") != "user":
                        continue
                    content = message.get("content")
                    if isinstance(content, str):
                        chunks.append(content)
                    elif isinstance(content, list):
                        chunks.extend(p["text"] for p in content if isinstance(p, dict)
                                      and p.get("type") in ("text", "input_text")
                                      and isinstance(p.get("text"), str))
                if chunks:
                    payload["aura_user_text"] = "\\n".join(chunks)
            session.reset_unanswered_user_items()
            await self._start_append(
                payload,''')],
"model_executor/models/aura_omni/duplex/plugin.py": [
('''        public_payload = {key: value for key, value in payload.items() if not str(key).startswith("_")}
        if public_payload.get("type") == "conversation"''',
'''        public_payload = {key: value for key, value in payload.items() if not str(key).startswith("_")}
        # OMNIDUPLEX_TYPED_TURNS_V1
        user_text = payload.get("aura_user_text")
        typed_turn = public_payload.get("type") == "conversation" and isinstance(user_text, str) and bool(user_text.strip())
        if public_payload.get("type") == "conversation"'''),
('''        if mm and (not has_audio or (not is_speech and near_silent)):''',
'''        if typed_turn:
            is_speech = False
            wav = np.linspace(1e-4, -1e-4, max(1600, sample_rate_hz // 10), dtype=np.float32)
            has_audio = True
        if mm and (not has_audio or (not is_speech and near_silent)):'''),
('''        item_id = payload.get("realtime_item_id")''',
'''        if typed_turn:
            additional_information["aura_user_text"] = user_text
        item_id = payload.get("realtime_item_id")'''),
('''        if is_speech:
            # A new utterance drops results''',
'''        if is_speech or typed_turn:
            # A new utterance drops results'''),
],
"model_executor/stage_input_processors/aura_omni.py": [
('''        if additional_info.get("is_speech") is False:
            transcript = ""
        multi_modal_data = {}''',
'''        if additional_info.get("is_speech") is False:
            transcript = ""
        # OMNIDUPLEX_TYPED_TURNS_V1
        user_text = additional_info.get("aura_user_text")
        if isinstance(user_text, str) and user_text.strip():
            transcript = user_text
        multi_modal_data = {}''')]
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
    if relative.endswith("/plugin.py"):
        # Gate the shared runner change to Aura only.
        updated += "\nAuraDuplexPlugin.supports_omniduplex_typed_turns = True\n"
    compile(updated, str(path), "exec")
    pending.append((path, original, updated))
for path, original, updated in pending:
    backup = path.with_name(path.name + ".omniduplex-text.bak")
    if not backup.exists():
        backup.write_text(original)
    path.write_text(updated)
    print("Patched:", path)
print("Text compatibility patch complete")
