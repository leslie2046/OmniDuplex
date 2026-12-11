"""Install a narrowly scoped observer hook in the pinned upstream runtime."""
from pathlib import Path
import importlib.util

MARKER = "# OmniDuplex request-local stage timing"
ANCHOR = "        segment = req_state.streaming.segment(stage_id)\n"
HOOK = """        # OmniDuplex request-local stage timing
        observe = getattr(self.plugin, "observe_stage_timing", None)
        if callable(observe):
            observe(stage_id, output, req_state, self.stage_pools[stage_id])
"""

RAW_MARKER = "# OmniDuplex raw stage terminal timing"
RAW_ANCHOR = "        req_state.finished_stage_ids.add(stage_id)\n"
RAW_HOOK = """        # OmniDuplex raw stage terminal timing
        observe = getattr(getattr(self, "plugin", None), "observe_raw_stage_terminal", None)
        if callable(observe) and req_state.session_owned:
            observe(stage_id, eco, req_state)
"""


def patch_raw_terminal():
    spec = importlib.util.find_spec("vllm_omni.engine.orchestrator")
    if spec is None or spec.origin is None:
        raise RuntimeError("Cannot locate upstream Orchestrator")
    path = Path(spec.origin)
    source = path.read_text()
    if RAW_MARKER in source:
        if RAW_HOOK not in source:
            raise RuntimeError("Unexpected existing raw terminal timing patch")
        return
    start = source.index("    async def _apply_raw_terminal_stage_finish(")
    end = source.index("\n    def ", start)
    section = source[start:end]
    if section.count(RAW_ANCHOR) != 1:
        raise RuntimeError("Unsupported upstream raw terminal timing hook")
    source = source[:start] + section.replace(RAW_ANCHOR, RAW_HOOK + RAW_ANCHOR) + source[end:]
    compile(source, str(path), "exec")
    path.write_text(source)


def patch():
    patch_raw_terminal()
    spec = importlib.util.find_spec("vllm_omni.engine.duplex_orchestrator")
    if spec is None or spec.origin is None:
        raise RuntimeError("Cannot locate upstream DuplexOrchestrator")
    path = Path(spec.origin)
    source = path.read_text()
    if MARKER in source:
        if HOOK not in source:
            raise RuntimeError("Unexpected existing timing patch")
        return
    # Limit the edit to the actual interceptor, before it modifies finished.
    start = source.index("    async def _intercept_stage_output(")
    end = source.index("\n    def ", start)
    section = source[start:end]
    if section.count(ANCHOR) != 1:
        raise RuntimeError("Unsupported upstream stage timing hook")
    source = source[:start] + section.replace(ANCHOR, HOOK + ANCHOR) + source[end:]
    compile(source, str(path), "exec")
    path.write_text(source)

if __name__ == "__main__":
    patch()
