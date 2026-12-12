"""Notify the Cascade plugin when the session accepts a terminal Judge decision."""
from importlib.util import find_spec
from pathlib import Path


def patch():
    spec = find_spec("vllm_omni")
    if spec is None or spec.origin is None:
        raise RuntimeError("vllm_omni is not installed")
    path = Path(spec.origin).parent / "engine/duplex/session/model_channel.py"
    source = path.read_text()
    anchor = """        response_id = session.active_response_id
        if isinstance(data_plane_request_id, str) and not auto_response:
            data_plane.mark_terminal(data_plane_request_id)
"""
    replacement = """        response_id = session.active_response_id
        if isinstance(data_plane_request_id, str) and not auto_response:
            if model_result.get("end_of_turn") is True and model_result.get("listen_source") == "response_judge":
                note_rejection = getattr(self._ctx.plugin, "note_judge_rejection", None)
                if callable(note_rejection):
                    note_rejection(model_state, data_plane_request_id)
            data_plane.mark_terminal(data_plane_request_id)
"""
    if replacement in source:
        return
    if source.count(anchor) != 1:
        raise RuntimeError("Unsupported native Judge history hook")
    source = source.replace(anchor, replacement)
    compile(source, str(path), "exec")
    path.write_text(source)


if __name__ == "__main__":
    patch()
