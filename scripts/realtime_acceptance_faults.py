"""R01 offline-fixture verifier. This module never creates a network target.

The caller must supply a process-owned session fixture. No CLI/credential/
application parameter can activate a fault on a deployed provider. Successful
offline isolation is not evidence of a real supplier or GPU failure recovery.
"""
from __future__ import annotations

import asyncio
import secrets


FAULT_PROMPT = "R01_SYNTHETIC_PROVIDER_FAILURE"
FOLLOWUP_PREFIX = "请只输出以下校验码："
PEER_PREFIX = "R01_PEER_CODE:"
EXPECTED_CODE = "api_llm_turn_failed"
NEUTRAL = frozenset({"session.stats", "duplex.session.stats", "turn.event", "duplex.turn.event",
                     "rate_limits.updated", "input_audio_buffer.processed"})


async def _tail(s, api, *, wait=0.25):
    """A bounded observation window; not a claim of infinite frame absence."""
    try:
        async with asyncio.timeout(wait):
            while True:
                e = await s.receive()
                api.require(e["type"] in NEUTRAL and api.no_tool(e), "fault_late_or_unexpected_event")
    except TimeoutError:
        return


async def _failed_turn(runner, ev, api, s, *, prompt=FAULT_PROMPT, expect_no_delta=False):
    """Expect exactly one request-scoped error and fully correlated failure."""
    req = api.require
    s.phase = "fault_input_ack"
    runner.budget.generation()
    user = "item_" + secrets.token_hex(12)
    s.inputs.add(user)
    content = [{"type": "input_text", "text": prompt}]
    await s.send("conversation.item.create", item={
        "id": user, "type": "message", "role": "user", "content": content})
    while True:
        event = await s.receive()
        kind = event["type"]
        if kind in NEUTRAL:
            continue
        item = api.obj(event.get("item"))
        req(kind == "conversation.item.added" and item.get("id") == user
            and item.get("type") == "message" and item.get("role") == "user"
            and item.get("content") == content, "fault_input_ack_invalid")
        break

    runner.budget.response_create()
    s.phase = "fault_response"
    await s.send("response.create")
    rid = iid = None
    assistant_added = output_added = output_done = assistant_done = False
    user_done = part_added = text_done = part_done = error_seen = False
    parts = []
    length = 0
    input_ref = False

    def check_item(event, *, initial):
        item = api.obj(event.get("item"))
        actual = api.ident(item.get("id"))
        req(actual is not None and actual not in s.inputs and actual == iid
            and event.get("item_id", actual) == actual
            and item.get("type") == "message" and item.get("role") == "assistant",
            "fault_foreign_item")
        value = api.message_text(item)
        if initial:
            req(value is None and item.get("status", "in_progress") == "in_progress",
                "fault_invalid_initial_item")
        else:
            req(item.get("status") == "failed" and (value or "") == "".join(parts),
                "fault_terminal_item_invalid")
        return item

    while True:
        event = await s.receive(allow_error=True)
        kind = event["type"]
        item = api.obj(event.get("item"))
        req(api.no_tool(event) and kind not in api.AUDIO_EVENTS, "fault_unexpected_tool_or_audio")
        if "session_id" in event:
            req(event["session_id"] == s.session_id, "fault_foreign_session")
        if kind == "error":
            req(rid is not None and not error_seen and api.error_code(event) == EXPECTED_CODE,
                "fault_error_code_or_order")
            found = api.response_id(event)
            req(found in (None, rid), "fault_foreign_response")
            error_seen = True
            continue
        if kind in NEUTRAL:
            continue
        if kind in ("conversation.item.added", "conversation.item.done"):
            if item.get("role") == "user":
                req(kind == "conversation.item.done" and item.get("id") == user and not user_done,
                    "fault_foreign_user_item")
                user_done = True
                continue
            req(rid is not None, "fault_item_before_response")
            if kind.endswith(".added"):
                req(not assistant_added and not error_seen, "fault_duplicate_item")
                iid = api.ident(item.get("id"))
                check_item(event, initial=True)
                assistant_added = True
            else:
                req(error_seen and output_done and not assistant_done, "fault_item_done_order")
                check_item(event, initial=False)
                assistant_done = True
            continue
        req(kind.startswith("response."), "fault_unexpected_event")
        found = api.response_id(event)
        if kind == "response.created":
            obj = api.obj(event.get("response"))
            req(rid is None and found is not None and found not in runner.responses
                and obj.get("status") == "in_progress" and obj.get("output_modalities") == ["text"],
                "fault_response_created_invalid")
            rid = found
            runner.responses.add(rid)
            input_ref |= api.check_input_ref(event, user)
            continue
        req(found == rid and rid is not None, "fault_foreign_response")
        input_ref |= api.check_input_ref(event, user)
        if kind in ("response.output_item.added", "response.output_item.done"):
            req(event.get("output_index", 0) == 0, "fault_output_index_invalid")
            if kind.endswith(".added"):
                req(assistant_added and not output_added and not error_seen, "fault_output_item_order")
                check_item(event, initial=True)
                output_added = True
            else:
                req(error_seen and output_added and not output_done and (not part_added or part_done),
                    "fault_output_item_order")
                check_item(event, initial=False)
                output_done = True
        elif kind in {"response.content_part.added", "response.content_part.done", "response.speak"} | api.TEXT_DELTAS | api.TEXT_DONE:
            req(output_added and not output_done and event.get("item_id") == iid
                and event.get("output_index", 0) == 0 and event.get("content_index", 0) == 0,
                "fault_content_item_invalid")
            if kind == "response.speak":
                req(not error_seen, "fault_late_speak")
            elif kind == "response.content_part.added":
                req(not error_seen and not part_added
                    and api.part_text(api.obj(event.get("part")), lifecycle=True) == "",
                    "fault_content_part_order")
                part_added = True
            elif kind in api.TEXT_DELTAS:
                delta = event.get("delta")
                req(not error_seen and part_added and not text_done and isinstance(delta, str)
                    and length + len(delta) <= api.MAX_TEXT, "fault_late_or_invalid_delta")
                parts.append(delta)
                length += len(delta)
            elif kind in api.TEXT_DONE:
                req(error_seen and part_added and not text_done and event.get("text") == "".join(parts),
                    "fault_text_done_invalid")
                text_done = True
            else:
                req(error_seen and text_done and not part_done
                    and api.part_text(api.obj(event.get("part")), lifecycle=True) == "".join(parts),
                    "fault_part_done_invalid")
                part_done = True
        elif kind == "response.done":
            obj = api.obj(event.get("response"))
            details = api.obj(obj.get("status_details"))
            outputs = obj.get("output")
            req(error_seen and assistant_done and obj.get("status") == "failed"
                and details.get("type") == "failed" and details.get("reason") == EXPECTED_CODE
                and isinstance(outputs, list) and len(outputs) == 1,
                "fault_failed_terminal_invalid")
            check_item({"item": outputs[0]}, initial=False)
            req(not expect_no_delta or length == 0, "fault_pre_response_text_unexpected")
            s.finished.add(rid)
            s.inputs.add(iid)
            ev.turns.append({"session_ref": runner.anonymous(s.session_id),
                             "response_ref": runner.anonymous(rid), "status": "failed",
                             "expected_fault_observed": True, "input_ref_observed": input_ref,
                             "partial_output_observed": length > 0})
            ev.checks["expected_provider_error"] = EXPECTED_CODE
            ev.checks["failed_response_terminal"] = True
            return
        else:
            raise api.CheckError("fault_unexpected_response_event")


async def verify_provider_recovery(runner, ev, api, *, fixture_session):
    """Two generations, one socket; no normal/public application entrypoint."""
    ev.checks["scope"] = "offline_mock_provider_only"
    async with fixture_session(ev) as s:
        sid = s.session_id
        created = ev.events["session.created"]
        updated = ev.events["session.updated"]
        await _failed_turn(runner, ev, api, s)
        await _tail(s, api)
        code = "OD" + secrets.token_hex(8).upper()
        # New independent input and strictly validated response using the
        # existing production acceptance reader; no retry or reconnect.
        await s.turn(FOLLOWUP_PREFIX + code, code)
        api.require(s.session_id == sid and ev.events["session.created"] == created
                    and ev.events["session.updated"] == updated,
                    "fault_session_reopened")
        await _tail(s, api)
        ev.checks["same_socket_recovered"] = True
        ev.checks["no_late_output_observed"] = True
        s.phase = "ready"
