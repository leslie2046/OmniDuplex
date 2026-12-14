"""Add explicit request-scoped metrics to the existing native metadata.

Keep the upstream response aggregate untouched for older WebUI clients.
"""
import ast
from importlib.util import find_spec
from pathlib import Path

RELATIVE = "engine/duplex/session/model_channel.py"
OLD = '        if response_request_metrics:\n            metadata["response_request_metrics"] = dict(response_request_metrics)'
NEW = '''        from omniduplex_native.request_trace import request_trace_snapshot
        request_trace = request_trace_snapshot(model_result)
        if request_trace is not None:
            metadata["omniduplex_request_trace"] = request_trace
''' + OLD


def apply(root):
    path = root / RELATIVE
    source = path.read_text()
    if source.count(NEW) == 1:
        return
    if source.count(OLD) != 1:
        raise RuntimeError("Unexpected native runtime metadata source for request trace correlation")
    source = source.replace(OLD, NEW, 1)
    ast.parse(source, filename=str(path))
    path.write_text(source)


if __name__ == "__main__":
    spec = find_spec("vllm_omni")
    if spec is None or not spec.origin:
        raise SystemExit("vllm_omni not installed")
    apply(Path(spec.origin).parent)
    print("Native database trace metadata patch applied")
