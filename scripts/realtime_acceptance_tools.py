"""F01: bounded, deterministic client function-call and continuation probe.

The only local "function" returns a one-time code from this test process.
Nothing in model-generated names or arguments can dispatch executable code,
network requests, files, MCP, or other external operations.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import secrets


TOOL_NAME = "od_acceptance_probe"
MAX_ARGUMENTS = 4096
NEUTRAL_EVENTS = frozenset({"session.stats", "turn.event", "rate_limits.updated",
                            "duplex.session.stats", "duplex.turn.event", "input_audio_buffer.processed"})
TEXT_DECISIONS = frozenset(("text_judging", "text_released", "text_listen",
                            "text_cancelled", "text_fallback", "text_interrupt", "text_queued"))
KEY = "challenge"
TOOL_SCHEMA = {
    "type": "function",
    "name": TOOL_NAME,
    "description": "Return a one-time acceptance code for the supplied challenge.",
    "parameters": {
        "type": "object",
        "properties": {KEY: {"type": "string"}},
        "required": [KEY],
        "additionalProperties": False,
    },
}


def _arguments(api, raw, challenge):
    """Validate exactly one bounded JSON object with no repeated keys."""
    api.require(isinstance(raw, str) and len(raw) <= MAX_ARGUMENTS, "invalid_tool_arguments")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate")
            result[key] = value
        return result

    def reject(_):
        raise ValueError("nonfinite")

    try:
        value = json.loads(raw, object_pairs_hook=unique, parse_constant=reject)
    except (ValueError, RecursionError):
        raise api.CheckError("invalid_tool_arguments") from None
    api.require(value == {KEY: challenge}, "tool_arguments_mismatch")


@dataclass
class Item:
    id: str
    kind: str
    call_id: str | None = None
    added: bool = False
    output_added: bool = False
    output_done: bool = False
    done: bool = False
    output_index: int | None = None
    chunks: list[str] = field(default_factory=list)
    length: int = 0
    arguments_done: bool = False
    part_added: bool = False
    text_done: bool = False
    part_done: bool = False
    speak: bool = False

    def append(self, api, value, limit, reason):
        api.require(isinstance(value, str) and self.length + len(value) <= limit, reason)
        self.length += len(value)
        self.chunks.append(value)


class Round:
    """Validate the actual Native tool-only projection and the text continuation.

    Native can publish a standalone tool response (no assistant message and
    no response-level modality field) or a tool inside an existing response
    with one empty assistant message. Both use the OD-v2 event names and the
    function-call ledger. Only the final continuation may contain text.
    """

    def __init__(self, api, session, runner, user, challenge, *, proof=None, decisions=None):
        self.api, self.s, self.runner = api, session, runner
        self.user, self.challenge, self.proof = user, challenge, proof
        self.rid = None
        self.items: dict[str, Item] = {}
        self.input_ref = False
        self.modalities = None
        self.user_done = False
        self.complete = False
        self.call_id = None
        self.text_decisions = decisions if decisions is not None else {}
        self.text_judging = False
        self.text_released = False
        self.semantic = api.obj(session.session_readback).get("overlap_policy") == "semantic_interrupt"

    def _text_decision(self, event):
        """Fresh manual user turn may have the final RJ gate before tool output.

        A function_call_output continuation is not a fresh user turn. Never
        classify a real negative, fallback, cancellation or foreign event as
        harmless statistics, and accept only the unambiguous idle YES path.
        """
        a = self.api
        reason = event.get("reason")
        label = reason if isinstance(reason, str) and reason in TEXT_DECISIONS else "other"
        self.text_decisions[label] = self.text_decisions.get(label, 0) + 1
        a.require(self.proof is None and self.rid is None and not self.complete,
                  "unexpected_tool_text_decision_phase")
        meta = a.obj(event.get("metadata"))
        a.require(event.get("session_id") == self.s.session_id
                  and meta.get("session_id", self.s.session_id) == self.s.session_id
                  and meta.get("input_item_id") == self.user
                  and event.get("input_item_id", self.user) == self.user
                  and "response_id" in meta and meta["response_id"] is None
                  and event.get("response_id") is None
                  and "ignored_input_item_ids" not in meta,
                  "foreign_tool_text_decision")
        a.require(self.semantic and event.get("policy") == "semantic_interrupt"
                  and event.get("action") == "listen"
                  and all(key not in meta or meta[key] == event.get(key)
                          for key in ("policy", "epoch", "action", "reason")),
                  "tool_text_decision_contract")
        if reason == "text_judging":
            a.require(not self.text_judging and not self.text_released,
                      "tool_text_decision_order")
            self.text_judging = True
        else:
            a.require(self.text_judging and not self.text_released,
                      "tool_text_decision_order")
            a.require(reason != "text_listen", "tool_input_ignored")
            a.require(reason != "text_cancelled", "tool_input_cancelled")
            a.require(reason != "text_fallback", "tool_judge_unconfirmed", blocked=True)
            a.require(reason == "text_released", "unexpected_tool_text_decision")
            self.text_released = True
        return False

    def _scope(self, event):
        api = self.api
        if "session_id" in event:
            api.require(event["session_id"] == self.s.session_id, "foreign_tool_session")

    def _user_done(self, item, kind):
        a = self.api
        a.require(item.get("id") == self.user and kind == "conversation.item.done"
                  and not self.user_done, "duplicate_or_foreign_tool_user_item")
        self.user_done = True

    def _call_identity(self, item, event, *, snapshot=False):
        a = self.api
        values = [v for v in (event.get("call_id"), item.get("call_id")) if v is not None]
        a.require(values and all(a.ident(v) for v in values) and len(set(values)) == 1,
                  "invalid_tool_call_id")
        cid = values[0]
        if snapshot:
            a.require(item.get("name") == TOOL_NAME, "unexpected_tool")
        if event.get("name") is not None:
            a.require(event["name"] == TOOL_NAME, "unexpected_tool")
        a.require(self.proof is None and self.call_id in (None, cid), "unexpected_tool_call")
        self.call_id = cid
        return cid

    def _snapshot(self, event, *, new=False, terminal=False):
        a = self.api
        item = a.obj(event.get("item"))
        kind, iid = item.get("type"), a.ident(item.get("id"))
        a.require(iid is not None and iid not in self.s.inputs
                  and event.get("item_id", iid) == iid, "foreign_tool_item")
        a.require(kind in ("function_call", "message"), "unexpected_tool_item")
        if kind == "function_call":
            cid = self._call_identity(item, event, snapshot=True)
            if terminal or item.get("arguments") not in (None, ""):
                _arguments(a, item.get("arguments"), self.challenge)
            if terminal:
                a.require(item.get("status", "completed") == "completed", "incomplete_tool_item")
        else:
            cid = None
            a.require(item.get("role") == "assistant", "unexpected_tool_item")
            value = a.message_text(item)
            if terminal and self.proof is not None:
                a.require(value is not None and value.strip() == self.proof, "tool_answer_mismatch")
            else:
                a.require(value is None, "unexpected_tool_response_content")
        found = self.items.get(iid)
        if new:
            a.require(found is None and len(self.items) < 2
                      and not any(old.kind == kind for old in self.items.values()), "duplicate_tool_item")
            found = self.items[iid] = Item(iid, kind, cid)
        a.require(found is not None and found.kind == kind and found.call_id == cid,
                  "foreign_tool_item")
        return found

    def _item_ref(self, event, kind):
        a = self.api
        iid = a.ident(event.get("item_id"))
        state = self.items.get(iid)
        a.require(state is not None and state.kind == kind, "foreign_tool_item")
        self._index(state, event)
        return state

    def _index(self, state, event):
        a = self.api
        if "output_index" in event:
            index = event["output_index"]
            a.require(type(index) is int and 0 <= index <= 1
                      and state.output_index in (None, index), "invalid_tool_output_index")
            state.output_index = index
        if "content_index" in event:
            a.require(type(event["content_index"]) is int and event["content_index"] == 0,
                      "invalid_content_index")

    def accept(self, event):
        a = self.api
        kind = event["type"]
        if kind == "overlap.decision":
            return self._text_decision(event)
        self._scope(event)
        a.require(kind not in a.AUDIO_EVENTS and not kind.startswith("console.mcp."),
                  "unexpected_audio" if kind in a.AUDIO_EVENTS else "unexpected_tool")
        item = a.obj(event.get("item"))
        if kind in ("conversation.item.added", "conversation.item.done"):
            if item.get("role") == "user":
                self._user_done(item, kind)
                return False
            a.require(self.rid is not None and not self.complete, "tool_item_before_response")
            state = self._snapshot(event, new=kind.endswith(".added"), terminal=kind.endswith(".done"))
            if kind.endswith(".added"):
                a.require(not state.added, "duplicate_tool_item")
                state.added = True
            else:
                a.require(state.output_done and not state.done, "tool_item_done_out_of_order")
                state.done = True
            return False
        if not kind.startswith("response."):
            # This case doesn't emit audio, session updates or tool settlement
            # before submitting a result. Neutral runtime statistics aren't
            # part of the function-call proof.
            a.require(kind in NEUTRAL_EVENTS, "unexpected_tool_event")
            return False
        found = a.response_id(event)
        if kind == "response.created":
            if self.proof is None and (self.semantic or self.text_judging):
                a.require(self.text_judging and self.text_released,
                          "tool_text_decision_order")
            a.require(self.rid is None and found is not None and found not in self.runner.responses,
                      "duplicate_or_invalid_tool_response")
            value = a.obj(event.get("response"))
            a.require(value.get("status") == "in_progress", "invalid_response_created")
            a.require(value.get("output", []) == [], "response_created_has_output")
            self.modalities = value.get("output_modalities")
            # The standalone tool-only projection omits a modality field.
            # Session.updated already certified text-only output; any explicit
            # contradictory declaration or real audio is still rejected.
            a.require(self.modalities == ["text"] or (self.proof is None and self.modalities is None),
                      "unexpected_response_modalities")
            self.rid = found
            self.runner.responses.add(found)
            self.input_ref |= a.check_input_ref(event, self.user)
            return False
        a.require(not self.complete and self.rid is not None and found == self.rid,
                  "foreign_or_late_tool_response")
        self.input_ref |= a.check_input_ref(event, self.user)
        if kind in ("response.output_item.added", "response.output_item.done"):
            state = self._snapshot(event, terminal=kind.endswith(".done"))
            self._index(state, event)
            if kind.endswith(".added"):
                a.require(state.added and not state.output_added, "tool_output_item_out_of_order")
                state.output_added = True
            else:
                a.require(state.output_added and not state.output_done, "tool_output_item_out_of_order")
                if state.kind == "function_call":
                    a.require(state.arguments_done, "tool_arguments_not_done")
                elif self.proof is not None:
                    a.require(state.part_done, "tool_text_part_not_done")
                state.output_done = True
        elif kind in ("response.function_call_arguments.delta", "response.function_call_arguments.done"):
            state = self._item_ref(event, "function_call")
            a.require(state.output_added and not state.output_done and not state.arguments_done,
                      "tool_arguments_out_of_order")
            a.require(self._call_identity({}, event) == state.call_id, "foreign_tool_call_id")
            if kind.endswith(".delta"):
                state.append(a, event.get("delta"), MAX_ARGUMENTS, "invalid_tool_arguments")
            else:
                a.require(state.length > 0, "missing_tool_arguments_delta")
                raw = event.get("arguments")
                _arguments(a, raw, self.challenge)
                _arguments(a, "".join(state.chunks), self.challenge)
                a.require("".join(state.chunks) == raw, "tool_argument_stream_mismatch")
                state.arguments_done = True
        elif kind == "response.speak":
            # Native may attach a reply-control notice to a text response.
            # It isn't actual PCM; no output audio or transcript is allowed.
            state = self._item_ref(event, "message")
            a.require(state.output_added and not state.output_done and not state.speak,
                      "unexpected_speak_event")
            state.speak = True
        elif kind in {"response.content_part.added", "response.content_part.done"} | a.TEXT_DELTAS | a.TEXT_DONE:
            a.require(self.proof is not None, "unexpected_text_before_tool")
            state = self._item_ref(event, "message")
            a.require(state.output_added and not state.output_done, "tool_text_out_of_order")
            if kind == "response.content_part.added":
                a.require(not state.part_added and not a.part_text(a.obj(event.get("part")), lifecycle=True),
                          "tool_text_part_out_of_order")
                state.part_added = True
            elif kind in a.TEXT_DELTAS:
                a.require(state.part_added and not state.text_done, "tool_text_out_of_order")
                state.append(a, event.get("delta"), a.MAX_TEXT, "invalid_text_delta")
            elif kind in a.TEXT_DONE:
                a.require(state.part_added and state.length > 0 and not state.text_done, "tool_text_out_of_order")
                a.require(isinstance(event.get("text"), str)
                          and event["text"].strip() == self.proof
                          and "".join(state.chunks).strip() == self.proof, "tool_answer_mismatch")
                state.text_done = True
            else:
                a.require(state.text_done and not state.part_done, "tool_text_part_out_of_order")
                a.require(a.part_text(a.obj(event.get("part")), lifecycle=True).strip() == self.proof,
                          "tool_answer_mismatch")
                state.part_done = True
        elif kind == "response.done":
            result = a.obj(event.get("response"))
            a.require(result.get("status") == "completed", "tool_response_not_completed")
            outputs = result.get("output")
            a.require(isinstance(outputs, list) and len(outputs) == len(self.items) and outputs,
                      "tool_terminal_output_mismatch")
            seen = set()
            for output in outputs:
                state = self._snapshot({"item": output}, terminal=True)
                a.require(state.id not in seen and state.done, "tool_terminal_output_mismatch")
                seen.add(state.id)
            # The only two accepted first-response shapes: a lone function
            # item, or that item plus the Native's empty assistant placeholder.
            function_items = [state for state in self.items.values() if state.kind == "function_call"]
            if self.proof is None:
                a.require(len(function_items) == 1 and function_items[0].arguments_done,
                          "expected_one_tool_call")
                if len(self.items) > 1:
                    a.require(self.modalities == ["text"], "unexpected_response_modalities")
            else:
                a.require(not function_items and len(self.items) == 1
                          and next(iter(self.items.values())).part_done, "incomplete_tool_continuation")
            self.complete = True
            self.s.finished.add(self.rid)
            self.s.inputs.update(self.items)
            return True
        else:
            raise a.CheckError("unexpected_tool_response_event")
        return False


async def _tail(s, api, *, reason, result_call=None, duration=0.25):
    """Finite anti-duplication observation, never a third generation request."""
    settled = False
    try:
        async with asyncio.timeout(duration):
            while True:
                event = await s.receive()
                kind = event["type"]
                if kind == "duplex.function_call.settled" and result_call is not None:
                    detail = api.obj(event.get("event"))
                    api.require(not settled and detail.get("session_id", s.session_id) == s.session_id
                                and detail.get("call_id") == result_call
                                and detail.get("state") == "accepted", reason)
                    settled = True
                    continue
                api.require(kind in NEUTRAL_EVENTS, reason)
    except TimeoutError:
        pass


async def run_function_call(runner, ev, api):
    """F01: one controlled local tool, one continuation, exactly two budgets."""
    challenge = "OD" + secrets.token_hex(6).upper()
    prompt = (
        f"必须调用 {TOOL_NAME}，只传 challenge 字符串 {challenge}。"
        "调用前不要回复文字。收到工具结果后只回复 JSON 中 code 对应的完整字符串，"
        "不要添加其他字符，也不要再次调用工具。"
    )
    config = {**api.SESSION_CONFIG, "tools": [TOOL_SCHEMA], "tool_choice": "auto"}
    async with runner.session(ev, key=runner.tool_key or runner.key, session_config=config,
                              expected_modalities=["text"], allow_tools=True,
                              expected_tools=[TOOL_SCHEMA]) as s:
        s.phase = "input_ack"
        runner.budget.generation()
        user = "item_" + secrets.token_hex(12)
        content = [{"type": "input_text", "text": prompt}]
        s.inputs.add(user)
        await s.send("conversation.item.create", item={
            "id": user, "type": "message", "role": "user", "content": content})
        while True:
            event = await s.receive()
            kind = event["type"]
            api.require(api.no_tool(event) and kind not in api.AUDIO_EVENTS
                        and not kind.startswith("response.") and kind != "overlap.decision",
                        "response_before_input_ack")
            if kind in ("conversation.item.added", "conversation.item.done"):
                item = api.obj(event.get("item"))
                api.require(kind == "conversation.item.added" and item.get("type") == "message"
                            and item.get("role") == "user" and item.get("id") == user
                            and item.get("content") == content, "invalid_tool_input_ack")
                break
        ev.checks["tool_user_item_ack"] = True

        s.phase = "tool_response"
        runner.budget.response_create()
        await s.send("response.create")
        decisions = {"initial": {}, "continuation": {}}
        ev.checks["tool_text_decisions"] = decisions
        first = Round(api, s, runner, user, challenge, decisions=decisions["initial"])
        while not first.accept(await s.receive()):
            pass
        ev.turns.append({"session_ref": runner.anonymous(s.session_id),
                         "response_ref": runner.anonymous(first.rid), "status": "completed",
                         "tool_arguments_matched": True, "input_ref_observed": first.input_ref})
        ev.checks["one_declared_function_call"] = True
        await _tail(s, api, reason="duplicate_or_early_tool_continuation")
        ev.checks["no_response_before_tool_output_observed"] = True

        # Generated AFTER the function call passed every check: the model
        # cannot learn the returned code from the user prompt or tool schema.
        # No arbitrary function is executed; this assignment is the entire
        # implementation of the synthetic local tool.
        proof = "OD" + secrets.token_hex(8).upper()
        result = json.dumps({"code": proof}, separators=(",", ":"))
        result_id = "item_" + secrets.token_hex(12)
        # Reserve before the result submission (it might trigger generation);
        # no automatic continuation or retry is allowed.
        runner.budget.generation()
        s.inputs.add(result_id)
        s.phase = "tool_output_ack"
        await s.send("conversation.item.create", item={
            "id": result_id, "type": "function_call_output", "call_id": first.call_id,
            "output": result, "status": "completed"})
        added = done = False
        while not done:
            event = await s.receive()
            kind = event["type"]
            api.require(not kind.startswith("response.") and kind not in api.AUDIO_EVENTS,
                        "response_before_tool_output_ack")
            if kind in ("conversation.item.added", "conversation.item.done"):
                item = api.obj(event.get("item"))
                api.require(item.get("id") == result_id and item.get("type") == "function_call_output"
                            and item.get("call_id") == first.call_id and item.get("output") == result,
                            "invalid_tool_output_ack")
                if kind.endswith(".added"):
                    api.require(not added, "duplicate_tool_output_ack")
                    added = True
                else:
                    api.require(added and item.get("status", "completed") == "completed",
                                "tool_output_ack_out_of_order")
                    done = True
            else:
                api.require(kind in NEUTRAL_EVENTS, "unexpected_tool_output_event")
        ev.checks["tool_output_ack"] = True
        await _tail(s, api, reason="duplicate_or_early_tool_continuation", result_call=first.call_id)
        ev.checks["no_auto_continuation_observed"] = True

        s.phase = "tool_continuation"
        runner.budget.response_create()
        await s.send("response.create")
        final = Round(api, s, runner, user, challenge, proof=proof,
                      decisions=decisions["continuation"])
        final.user_done = first.user_done
        while not final.accept(await s.receive()):
            pass
        ev.turns.append({"session_ref": runner.anonymous(s.session_id),
                         "response_ref": runner.anonymous(final.rid), "status": "completed",
                         "expected_answer_matched": True, "input_ref_observed": final.input_ref})
        ev.checks["continuation_exact_code"] = True
        await _tail(s, api, reason="late_or_duplicate_tool_event")
        ev.checks["no_late_tool_or_response_observed"] = True
        s.phase = "ready"
