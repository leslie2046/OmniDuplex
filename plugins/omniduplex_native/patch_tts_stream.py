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
        previous = (previous,) if isinstance(previous, str) else (previous or ())
        matches = [candidate for candidate in previous if source.count(candidate) == 1]
        if len(matches) == 1:
            updated = source.replace(matches[0], body, 1)
        elif matches:
            raise RuntimeError(f"Ambiguous TTS source in {relative}")
        else:
            if source.count(start) != 1:
                raise RuntimeError(f"Unexpected TTS source in {relative}")
            left = source.index(start)
            right = source.index(end, left + 1)
            updated = source[:left] + body + source[right:]
        ast.parse(updated, filename=str(path))
        changes[path] = updated

    old_routing = """        from omniduplex_native.tts_stream import Append, submit_append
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
    routing = old_routing.replace("Append, submit_append", "Append, route_native_append").replace(
        "            await submit_append(self.stage_pools[stage_id + 1], req_state.request_id, plan)",
        "            if not await route_native_append(self, stage_id + 1, req_state, plan):\n                return")
    capture_routing = routing.replace(
        "                await self.stage_pools[req_state.final_stage_id].append_text(plan)",
        """                await self.stage_pools[req_state.final_stage_id].append_text(plan)
                observe = getattr(self.plugin, "observe_stage_append", None)
                if callable(observe) and self.request_states.get(req_state.request_id) is req_state:
                    observe(req_state.request_id, req_state.final_stage_id, plan.text)""")
    replace("engine/duplex_orchestrator.py",
            "        if plan is not None:\n            source_stage_id = self._partial_forward_source_stage",
            "            source_stage_id = self._partial_forward_source_stage",
            capture_routing, previous=(routing, old_routing, old_routing.replace("[req_state.final_stage_id]", "[stage_id + 1]")))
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
    # The runner owns real session close/expire/runtime-failure/shutdown, not
    # response cancellation. Keep the close hook separate from audio fences.
    runner = root / "engine/duplex/session/runner.py"
    source = runner.read_text()
    close_hook = ("        from omniduplex_native.api_tts_transport import close_realtime_tts\n"
                  "        await close_realtime_tts(self.session)\n")
    cleanup = "        self._cleanup_duplex_session_state()\n"
    shutdown = "        self.session.close()\n        # shutdown clears runners without the normal close path"
    if close_hook not in source:
        if source.count(cleanup) != 3 or source.count(shutdown) != 1:
            raise RuntimeError("Unexpected upstream TTS session close hooks")
        source = source.replace(cleanup, cleanup + close_hook)
        source = source.replace(shutdown, close_hook + shutdown)
        ast.parse(source, filename=str(runner))
        changes[runner] = source
    elif source.count(close_hook) != 4:
        raise RuntimeError("Incomplete existing TTS session close hooks")

    for path, source in changes.items():
        path.write_text(source)


if __name__ == "__main__":
    apply(Path(find_spec("vllm_omni").origin).parent)
