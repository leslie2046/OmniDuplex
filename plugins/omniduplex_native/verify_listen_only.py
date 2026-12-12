"""Verify the installed native Runtime, including the exact Realtime validator."""
import inspect
from importlib.util import find_spec
from pathlib import Path


def verify_startup():
    """Check the installed patches without importing the Duplex runtime."""
    from omniduplex_native.patch_listen_only import EDITS
    spec = find_spec("vllm_omni")
    if spec is None or spec.origin is None:
        raise RuntimeError("vllm_omni is not installed")
    root = Path(spec.origin).parent
    for relative, edits in EDITS.items():
        source = (root / relative).read_text()
        if any(replacement not in source for _, replacement in edits):
            raise RuntimeError(f"Installed Runtime lacks listen_only changes in {relative}; rebuild the image")


def verify():
    verify_startup()
    from vllm_omni.engine.duplex import turn_detection
    from vllm_omni.engine.duplex import realtime_commands
    print("Turn detection module:", turn_detection.__file__, flush=True)
    print("Realtime commands module:", realtime_commands.__file__, flush=True)
    # Exercise the actual installed validator, not a version/tag comparison.
    for detector in ("semantic_vad", "server_vad"):
        for mode, interrupt in (("listen_only", False), ("barge_in_on_speech", True)):
            payload = {"overlap_policy": mode, "turn_detection": {
                "type": detector, "interrupt_response": interrupt, "create_response": True}}
            error = turn_detection.validate_realtime_turn_detection(payload)
            if error is not None:
                raise RuntimeError(f"Installed Runtime rejected {mode}/{detector}: {error}")
            configured, config = turn_detection.normalize_turn_detection_session_payload(payload)
            if not configured or config is None or config.overlap_policy != mode or config.interrupt_response is not interrupt or payload["overlap_policy"] != mode:
                raise RuntimeError(f"Installed Runtime normalized {mode}/{detector} incorrectly")
    from vllm_omni.engine.duplex.session.runner import DuplexSessionRunner
    source = inspect.getsource(DuplexSessionRunner._on_command)
    if "DuplexOverlapPolicy.LISTEN_ONLY.value" not in source:
        raise RuntimeError("Installed Runtime lacks the listen_only playback ACK promotion patch")
    from vllm_omni.engine.duplex.session.emitter import SessionEmitter
    if "A generation terminal is not a playback terminal" not in inspect.getsource(SessionEmitter._apply_outbound_session_event):
        raise RuntimeError("Installed Runtime lacks the listen_only generation/playback gate")
    if 'session.reserve_history_item(f"item_{prior_response}")' not in inspect.getsource(DuplexSessionRunner._defer_commit_behind_active_response):
        raise RuntimeError("Installed Runtime lacks the listen_only ACK history reservation")
    # Exercise the actual installed release method with both event orderings.
    from types import SimpleNamespace
    from unittest.mock import Mock, patch
    from vllm_omni.engine.duplex.session import runner
    if "_maybe_release_listen_only_turn()" not in inspect.getsource(DuplexSessionRunner._run):
        raise RuntimeError("Installed Runtime lacks the mailbox release recheck")
    for busy_sequence in ((True, False, False), (False, False)):
        pending = {"audio": "retained"}
        state = SimpleNamespace(
            deferred_response_create=True, deferred_precreate_response=True,
            mergeable_committed_audio=lambda: pending,
        )
        fake = SimpleNamespace(
            session=SimpleNamespace(
                state=runner.DuplexSessionState.OPEN,
                config=SimpleNamespace(overlap_policy="listen_only"),
                capabilities=SimpleNamespace(supports_turn_commit_only=True),
            ),
            model_state=state, run=SimpleNamespace(closing=False), tasks=object(),
            _session_auto_responds=lambda: False,
            _promote_deferred_overlap_later=Mock(),
        )
        for busy in busy_sequence:
            with patch.object(runner.helpers, "response_in_progress", return_value=busy):
                DuplexSessionRunner._maybe_release_listen_only_turn(fake)
            if busy:
                assert state.deferred_response_create
                fake._promote_deferred_overlap_later.assert_not_called()
        fake._promote_deferred_overlap_later.assert_called_once_with(pending, True)
        assert not state.deferred_response_create and not state.deferred_precreate_response
    print("Native listen_only Runtime validation passed (playback gate + history reservation + deferred release)", flush=True)


if __name__ == "__main__":
    verify()
