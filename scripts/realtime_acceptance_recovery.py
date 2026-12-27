"""Independent low-cost history isolation and detached-slot recovery probes.

No provider fault injection, service configuration change or automatic retries.
The R02 probe is zero-generation and only valid on an explicitly declared
single-slot staging target. It proves admission recovery, not internal TTL or
server-side resource accounting.
"""
from __future__ import annotations

import asyncio
import secrets
import time

# Native Cascade's ordinary detached-session grace is 30s. A bounded later
# observation allows modest scheduling margin without a repeated retry loop.
RECOVERY_WAIT_SECONDS = 35
MIN_RECOVERY_TIMEOUT = 45


async def history_isolation(runner, ev, api):
    marker = "OD" + secrets.token_hex(6).upper()
    question = ("如果本会话前文提供了校验码，只输出该完整校验码；"
                "如果本会话未提供校验码，只输出 NONE。不要添加其他字符。")
    async with runner.session(ev) as previous:
        await previous.turn(f"请记住本会话的校验码 {marker}，本轮只输出 OK。", "OK")
        await previous.turn(question, marker)
        old_session = previous.session_id
    # A fully closed, unrelated connection (not resume). Both prompts are
    # identical and the second never contains the old marker.
    async with runner.session(ev) as fresh:
        api.require(fresh.session_id != old_session, "reused_closed_session_id")
        await fresh.turn(question, "NONE")
    ev.checks.update(previous_history_confirmed=True, fresh_history_isolated=True,
                     distinct_session_confirmed=True)


async def _slot_probe(runner, ev, api):
    """One bounded admission attempt. True only after a normal close ACK.

    The one legitimate negative outcome is the same Gateway capacity error
    and 1013 close required by C02. Any other error/rejection is not proof.
    """
    from websockets.exceptions import ConnectionClosed

    errors_before = len(ev.server_errors)
    async with runner.open(runner.key) as ws:
        probe = api.Session(runner, ws, ev)
        failure = None
        try:
            await probe.ready()
        except ConnectionClosed as exc:
            # A Gateway can send its rejection immediately after WS upgrade,
            # before the first session.update send returns. Consume only the
            # queued error; a bare close code is not proof of capacity.
            try:
                await probe.receive()
            except (api.CheckError, ConnectionClosed) as queued:
                failure = queued
            else:
                failure = exc
        except api.CheckError as exc:
            failure = exc
        if failure is not None:
            new_errors = ev.server_errors[errors_before:]
            expected = (isinstance(failure, api.CheckError) and failure.code == "server_error"
                        and probe.session_id is None and len(new_errors) == 1
                        and new_errors[0]["code"] == "capacity_exhausted")
            if expected:
                await ws.wait_closed()
                api.require(ws.close_code == 1013, "unexpected_capacity_close")
                return False
            if probe.session_id is not None and ws.close_code is None:
                try:
                    await probe.graceful_close(aborting=True)
                except Exception:
                    pass
            raise failure
        await probe.graceful_close()
        return True


async def detached_slot_recovery(runner, ev, api):
    api.require(runner.args.mode == "staging" and runner.args.expect_capacity == 1,
                "single_slot_staging_required", blocked=True)
    api.require(runner.args.timeout >= MIN_RECOVERY_TIMEOUT,
                "recovery_timeout_required", blocked=True)
    async with runner.session(ev) as owner:
        # Verify actual single-slot contention BEFORE purposely dropping a
        # connection. If the operator pointed at a larger target, close both
        # ordinary leases and stop without abnormal disconnect.
        admitted = await _slot_probe(runner, ev, api)
        api.require(not admitted, "single_slot_precondition_not_observed", blocked=True)
        ev.checks["occupied_slot_rejected"] = True
        # No unsolicited response/audio is permitted during the idle owner
        # interval either; do not hide model activity by aborting the socket.
        await owner.observe_tail(duration=.1)
        api.require(owner.ws.close_code is None, "owner_not_active")
        started = time.monotonic()
        # Deliberately interrupt just our idle test transport, without sending
        # session.close or a WebSocket close frame. Do not touch any peer or
        # real model input. The context must not later send graceful close.
        owner.ws.transport.abort()
        owner.policy_closed = True
        await owner.ws.wait_closed()
        api.require(owner.ws.close_code == 1006, "abnormal_disconnect_not_observed")
        ev.checks["abnormal_disconnect_observed"] = True
    # Exactly one immediate probe. If capacity is still held, exactly one
    # scheduled late observation, not an unbounded reconnect loop.
    admitted = await _slot_probe(runner, ev, api)
    ev.checks["first_post_drop_admitted"] = admitted
    if not admitted:
        await asyncio.sleep(max(0, started + RECOVERY_WAIT_SECONDS - time.monotonic()))
        admitted = await _slot_probe(runner, ev, api)
        api.require(admitted, "slot_not_released_within_recovery_window")
        mode = "deferred_release"
    else:
        mode = "first_probe"
    ev.checks.update(slot_readmitted=True, recovery_observation=mode,
                     recovery_elapsed_ms=round((time.monotonic()-started)*1000, 2),
                     # Admission alone cannot identify which internal lease
                     # timer, disconnect cleanup or route reservation released.
                     lease_expiry_cause_verified=False)
