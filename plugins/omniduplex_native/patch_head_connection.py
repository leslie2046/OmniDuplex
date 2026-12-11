"""Guarded instrumentation of the pinned native headless launch path."""
from importlib.util import find_spec
from pathlib import Path

OLD = '    return manager\n\n\ndef launch_headless_llm_replicas('
NEW = '''    if os.environ.get("OMNI_HEAD_CONNECTION_MONITOR", "0") == "1":
        from omniduplex_native.head_connection import monitor_registered_replica
        monitor_registered_replica(manager, address=omni_master_address,
                                   port=omni_master_port, generation=response.deployment_id)
    return manager


def launch_headless_llm_replicas('''
CLEANUP_OLD = '                manager.shutdown()\n'
CLEANUP_NEW = '''                monitor = getattr(manager, "_omniduplex_head_connection", None)
                if monitor is not None:
                    monitor.close()
                manager.shutdown()
'''

def patch():
    path = Path(find_spec("vllm_omni").origin).parent / "engine/stage_engine_startup.py"
    source = path.read_text()
    for old, new in ((OLD, NEW), (CLEANUP_OLD, CLEANUP_NEW)):
        if new in source:
            continue
        if source.count(old) != 1:
            raise RuntimeError("Unsupported native head connection hook")
        source = source.replace(old, new, 1)
    compile(source, str(path), "exec")
    path.write_text(source)

if __name__ == "__main__":
    patch()
