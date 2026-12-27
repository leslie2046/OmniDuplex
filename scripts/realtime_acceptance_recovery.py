"""Independent low-cost history isolation and detached-slot recovery probes.

No provider fault injection, service configuration change or automatic retries.
C02/R02 are zero-generation and only valid on an explicitly declared
idle staging target with 1–16 slots. It proves admission recovery, not internal TTL or
server-side resource accounting.
"""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
import secrets
import time

# Native Cascade's ordinary detached-session grace is 30s. A bounded later
# observation allows modest scheduling margin without a repeated retry loop.
RECOVERY_WAIT_SECONDS = 35
MIN_RECOVERY_TIMEOUT = 45
MAX_DECLARED_CAPACITY = 16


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


async def _slot_probe(runner, ev, api, *, capacity, known_ids, after_drop=False):
    """One bounded admission attempt, classified by observed rejection layer.

    The contention precondition is strictly Gateway capacity error + 1013 as
    in C02. Only after our intentional abnormal disconnect may an exact
    declared-capacity Native Head exhaustion be a temporary occupied-slot outcome.
    Neither rejection is recovery; a fresh admitted session must close normally.
    """
    from websockets.exceptions import ConnectionClosed

    errors_before = len(ev.server_errors)
    async with runner.open(runner.key) as ws:
        probe = api.Session(runner, ws, ev)
        close_attempted = False
        try:
            failure = None
            try:
                await probe.ready()
            except ConnectionClosed as exc:
                # A Gateway can send its rejection immediately after WS
                # upgrade, before the initial send returns. Consume the
                # queued error; the close code alone isn't capacity proof.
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
                if (isinstance(failure, api.CheckError) and failure.code == "server_error"
                        and probe.session_id is None and len(new_errors) == 1
                        and new_errors[0].get("phase") == "session_update"):
                    error = new_errors[0]
                    if error["code"] == "capacity_exhausted":
                        await ws.wait_closed()
                        api.require(ws.close_code == 1013, "unexpected_capacity_close")
                        return "gateway"
                    if (after_drop and error["code"] == "resource_exhausted"
                            and error.get("capacity_scope") == "head"
                            and error.get("capacity_limit") == capacity):
                        # Only the precise parsed Native Head limit is a
                        # temporary occupied-slot outcome; no acquired lease.
                        return "head"
                raise failure
            api.require(probe.session_id not in known_ids, "reused_capacity_session_id")
            known_ids.add(probe.session_id)
            await _idle(probe, api, .1)
            close_attempted = True
            await probe.graceful_close()
            return "admitted"
        finally:
            # A partially acknowledged admission may already own a lease.
            # Clean up even on timeout/cancellation; don't retry an uncertain
            # close ACK or send close to a capacity-rejected socket.
            if probe.session_id is not None and ws.close_code is None and not close_attempted:
                try:
                    await probe.graceful_close(aborting=True)
                except Exception:
                    pass


def _capacity(runner, api):
    capacity = runner.args.expect_capacity
    api.require(runner.args.mode == "staging" and type(capacity) is int and 1 <= capacity <= MAX_DECLARED_CAPACITY,
                "declared_capacity_staging_required", blocked=True)
    return capacity


async def _idle(session, api, duration):
    """A bounded client observation, not an inference about private leases."""
    api.require(session.ws.close_code is None, "capacity_peer_not_active")
    try:
        async with asyncio.timeout(duration):
            while True:
                e = await session.receive()
                kind = e["type"]
                api.require(api.no_tool(e) and kind not in api.AUDIO_EVENTS
                            and not kind.startswith(("response.", "conversation.item.", "input_audio_buffer."))
                            and kind not in ("session.created", "session.updated", "session.resumed",
                                             "playback.acknowledged", "output_audio_buffer.cleared",
                                             "overlap.decision", "duplex.input.processing"),
                            "capacity_idle_unexpected_event")
    except TimeoutError:
        pass
    api.require(session.ws.close_code is None, "capacity_peer_not_active")


async def _idle_all(sessions, api, duration):
    if not sessions:
        await asyncio.sleep(duration)
        return
    results = await asyncio.gather(*(_idle(session, api, duration) for session in sessions),
                                   return_exceptions=True)
    # All reads complete before any close/send on the same socket.
    for result in results:
        if isinstance(result, BaseException):
            raise result


async def _admit_peer(stack, runner, ev, api, ids):
    peer = await stack.enter_async_context(runner.session(ev))
    api.require(peer.session_id not in ids, "reused_capacity_session_id")
    ids.add(peer.session_id)
    ev.checks["initial_distinct_ready_sessions"] = len(ids)
    return peer


async def capacity_rejection_release(runner, ev, api):
    capacity = _capacity(runner, api)
    ids = set()
    ev.checks["declared_capacity"] = capacity
    async with AsyncExitStack() as peers_stack:
        peers = [await _admit_peer(peers_stack, runner, ev, api, ids) for _ in range(capacity - 1)]
        async with AsyncExitStack() as owner_stack:
            owner = await _admit_peer(owner_stack, runner, ev, api, ids)
            await _idle_all([*peers, owner], api, .1)
            precondition = await _slot_probe(runner, ev, api, capacity=capacity, known_ids=ids)
            api.require(precondition == "gateway", "expected_capacity_rejection")
            ev.checks["capacity_rejected"] = True
            await _idle_all([*peers, owner], api, .1)
        # Only the selected owner's lease is closed. The remaining N-1
        # admitted sockets continue to occupy exactly their original slots.
        await _idle_all(peers, api, runner.args.release_wait)
        first = await _slot_probe(runner, ev, api, capacity=capacity, known_ids=ids)
        api.require(first == "admitted", "slot_not_readmitted_after_close")
        await _idle_all(peers, api, .1)
        ev.checks.update(slot_readmitted=True, retained_idle_peers=len(peers),
                         distinct_replacement_confirmed=True)


async def detached_slot_recovery(runner, ev, api):
    capacity = _capacity(runner, api)
    api.require(runner.args.timeout >= MIN_RECOVERY_TIMEOUT,
                "recovery_timeout_required", blocked=True)
    ids = set()
    ev.checks["declared_capacity"] = capacity
    async with AsyncExitStack() as peers_stack:
        peers = [await _admit_peer(peers_stack, runner, ev, api, ids) for _ in range(capacity - 1)]
        async with AsyncExitStack() as owner_stack:
            owner = await _admit_peer(owner_stack, runner, ev, api, ids)
            # Confirm N+1 exact Gateway rejection *before* purposeful abort.
            # An unexpectedly admitted challenger is cleanly closed by probe.
            precondition = await _slot_probe(runner, ev, api, capacity=capacity, known_ids=ids)
            api.require(precondition == "gateway", "single_slot_precondition_not_observed"
                        if capacity == 1 else "declared_capacity_precondition_not_observed", blocked=True)
            ev.checks["occupied_slot_rejected"] = True
            await _idle_all([*peers, owner], api, .1)
            api.require(owner.ws.close_code is None, "owner_not_active")
            owner.ws.transport.abort()
            owner.policy_closed = True
            await owner.ws.wait_closed()
            api.require(owner.ws.close_code == 1006, "abnormal_disconnect_not_observed")
            started = time.monotonic()
            ev.checks["abnormal_disconnect_observed"] = True
        # Exactly one immediate probe. Only exact Gateway or declared Native
        # Head capacity exhaustion allows one scheduled later observation.
        first = await _slot_probe(runner, ev, api, capacity=capacity, known_ids=ids, after_drop=True)
        ev.checks["first_post_drop_admitted"] = first == "admitted"
        if first != "admitted":
            ev.checks["first_post_drop_rejection_scope"] = first
            await _idle_all(peers, api, max(0, started + RECOVERY_WAIT_SECONDS - time.monotonic()))
            late = await _slot_probe(runner, ev, api, capacity=capacity, known_ids=ids, after_drop=True)
            if late != "admitted":
                ev.checks["late_post_drop_rejection_scope"] = late
            api.require(late == "admitted", "slot_not_released_within_recovery_window")
            mode = "deferred_release"
        else:
            mode = "first_probe"
        await _idle_all(peers, api, .1)
        ev.checks.update(slot_readmitted=True, recovery_observation=mode,
                         recovery_elapsed_ms=round((time.monotonic()-started)*1000, 2),
                         retained_idle_peers=len(peers), distinct_replacement_confirmed=True,
                         # Admission alone cannot identify internal lease timer.
                         lease_expiry_cause_verified=False)
