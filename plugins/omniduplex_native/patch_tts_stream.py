"""Adapt the pinned duplex router to await Talker text updates inline."""
import ast
from importlib.util import find_spec
from pathlib import Path


def apply(root):
    changes = {}

    def replace(relative, start, end, body, *, previous=None):
        path = root / relative
        source = path.read_text()
        if body in source:
            return
        if previous is not None and source.count(previous) == 1:
            updated = source.replace(previous, body, 1)
        else:
            if source.count(start) != 1:
                raise RuntimeError(f"Unexpected TTS source in {relative}")
            left = source.index(start)
            right = source.index(end, left + 1)
            updated = source[:left] + body + source[right:]
        ast.parse(updated, filename=str(path))
        changes[path] = updated

    routing = """        from omniduplex_native.tts_stream import Append, submit_append
        from omniduplex_native.api_tts_profile import SpeechUpdate
        if isinstance(plan, SpeechUpdate):
            if plan.text or plan.final:
                await self.stage_pools[req_state.final_stage_id].append_text(plan)
            req_state.skip_legacy_stage_forward = True
        elif isinstance(plan, Append):
            await submit_append(self.stage_pools[stage_id + 1], req_state.request_id, plan)
            req_state.skip_legacy_stage_forward = True
        elif plan is not None:
"""
    replace("engine/duplex_orchestrator.py",
            "        if plan is not None:\n            source_stage_id = self._partial_forward_source_stage",
            "            source_stage_id = self._partial_forward_source_stage",
            routing, previous=routing.replace("[req_state.final_stage_id]", "[stage_id + 1]"))
    replace("model_executor/models/aura_omni/duplex/plugin.py",
            "        from vllm_omni.model_executor.models.aura_omni.duplex.sentence_tts import (",
            "    def commit_model_context(",
            """        from omniduplex_native.tts_stream import aura_plan
        return aura_plan(self, orchestrator, stage_id, output, req_state)

""")
    replace("model_executor/stage_input_processors/aura_omni.py",
            '            tts_info["text"] = [text]',
            "        if ref_code_len is not None:",
            """            tts_info["text"] = [text]
        from omniduplex_native.tts_stream import condition
        condition(tts_info, source_output)
        if "input_stream" in tts_info:
            non_streaming_mode = False
""")
    for path, source in changes.items():
        path.write_text(source)


if __name__ == "__main__":
    apply(Path(find_spec("vllm_omni").origin).parent)
