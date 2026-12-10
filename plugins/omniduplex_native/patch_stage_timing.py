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

def patch():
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
