"""Opt-in native phase locks for same-host headless worker initialization."""
import ast
from importlib.util import find_spec
from pathlib import Path

OLD = "        omni_stage_id=stage_id,\n        omni_coordinator_address=response.coordinator_router_address,\n        omni_replica_base_id=response.replica_id,\n    )\n    logger.info(\n        \"[Headless] Stage %d replica id=%d up (coord=%s)\","
NEW = "        omni_stage_id=stage_id,\n        omni_coordinator_address=response.coordinator_router_address,\n        omni_replica_base_id=response.replica_id,\n        omni_parallel_stage_init=os.environ.get(\"OMNI_HEADLESS_PHASE_LOCK\") == \"1\",\n    )\n    logger.info(\n        \"[Headless] Stage %d replica id=%d up (coord=%s)\","

def verify():
    spec = find_spec("vllm_omni")
    if spec is None or not spec.origin:
        raise RuntimeError("vllm_omni is not installed")
    path = Path(spec.origin).parent / "engine/stage_engine_startup.py"
    if path.read_text().count(NEW) != 1:
        raise RuntimeError("Headless initialization phase-lock patch missing; rebuild the image")
    print("Native headless phase-lock validation passed", flush=True)

def apply():
    spec = find_spec("vllm_omni")
    if spec is None or not spec.origin:
        raise RuntimeError("vllm_omni is not installed")
    path = Path(spec.origin).parent / "engine/stage_engine_startup.py"
    source = path.read_text()
    if source.count(NEW) != 1:
        if source.count(OLD) != 1:
            raise RuntimeError("Unexpected headless startup source; rebase the phase-lock patch")
        source = source.replace(OLD, NEW, 1)
        ast.parse(source, filename=str(path))
        path.write_text(source)
    verify()

if __name__ == "__main__":
    apply()
