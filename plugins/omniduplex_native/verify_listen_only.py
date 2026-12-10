"""Verify the installed native Runtime, including the exact Realtime validator."""
import inspect


def verify():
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
    print("Native listen_only Runtime validation passed (playback gate + history reservation)", flush=True)


if __name__ == "__main__":
    verify()
