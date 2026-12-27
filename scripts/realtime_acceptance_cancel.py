"""C03: verify observable concurrent text-stream cancellation and peer survival.

No reliance on response.created alone, sleep to trigger cancellation, or claims
about internal GPU overlap. Real target may leave this test BLOCKED if streams
are too short or serialized. The caller owns the unchanged generation budget.
"""
import asyncio
from dataclasses import dataclass
import secrets
import time


@dataclass
class Probe:
    changed: asyncio.Event
    response_id: str | None = None
    first_delta: float | None = None
    last_delta: float | None = None
    terminal_at: float | None = None
    terminal_status: str | None = None
    cancel_requested: bool = False

    def delta(self, rid, at):
        if self.first_delta is None:
            self.response_id = rid
            self.first_delta = at
        self.last_delta = at
        self.changed.set()

    def terminal(self, status, at):
        self.terminal_at = at
        self.terminal_status = status
        self.changed.set()


def payload(marker):
    expected = marker + " " + " ".join(str(i) for i in range(1,37))
    return "只输出以下内容，逐字复制，不要解释、Markdown或添加其他字符：" + expected, expected


async def run_case(runner, ev, api):
    req=api.require
    config={**api.SESSION_CONFIG, "max_output_tokens":192}
    changed=asyncio.Event()
    a,b=Probe(changed),Probe(changed)
    markers=["OD"+secrets.token_hex(8).upper() for _ in range(3)]
    pa, ea=payload(markers[0])
    pb, eb=payload(markers[1])
    async with runner.session(ev,session_config=config) as sa:
        async with runner.session(ev,session_config=config) as sb:
            req(sa.session_id != sb.session_id,"c03_duplicate_session_id")
            for s in (sa,sb):
                # An explicitly contradictory output cap is not safe to use.
                actual=s.session_readback.get("max_output_tokens")
                req(actual is None or (type(actual) is int and 0<actual<=192),
                    "c03_output_cap_unconfirmed",blocked=True)
            tasks=[asyncio.create_task(sa.turn(pa,ea,probe=a)),
                   asyncio.create_task(sb.turn(pb,eb,probe=b))]
            for task in tasks:
                task.add_done_callback(lambda _:changed.set())
            cancel_at=None
            try:
                # Wake on nonempty, correlated text deltas or terminal/task
                # changes. If either completes before both first deltas, don't
                # send a cancel and don't manufacture evidence.
                while True:
                    if any(t.done() for t in tasks):
                        for task in tasks:
                            if task.done():
                                task.result()
                    if a.terminal_at is not None or b.terminal_at is not None:
                        break
                    if a.first_delta is not None and b.first_delta is not None:
                        cancel_at=time.monotonic()
                        a.cancel_requested=True
                        ev.checks["cancel_sent_during_observed_streams"]=True
                        await sa.send("response.cancel",response_id=a.response_id)
                        break
                    changed.clear()
                    await changed.wait()
                await asyncio.gather(*tasks)
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks,return_exceptions=True)
            ev.checks.update(two_nonempty_streams=bool(a.first_delta is not None and b.first_delta is not None),
                             cancelled_terminal_observed=a.terminal_status=="cancelled",
                             peer_completed=b.terminal_status=="completed")
            req(cancel_at is not None,"c03_active_overlap_not_observed",blocked=True)
            req(a.terminal_status=="cancelled","c03_cancel_ack_not_observed",blocked=True)
            req(a.terminal_at is not None and b.terminal_at is not None and
                max(a.first_delta,b.first_delta)<cancel_at<a.terminal_at<b.terminal_at,
                "c03_cancel_overlap_not_observed",blocked=True)
            req(b.last_delta is not None and b.last_delta>a.terminal_at,
                "c03_peer_output_after_cancel_not_observed",blocked=True)
            ev.checks.update(peer_output_after_cancel=True,observed_active_overlap=True,
                             first_delta_to_cancel_ms=round((cancel_at-max(a.first_delta,b.first_delta))*1000,2),
                             cancel_ack_client_ms=round((a.terminal_at-cancel_at)*1000,2),
                             peer_output_after_cancel_ms=round((b.last_delta-a.terminal_at)*1000,2))
            # Both strict tail windows have completed. The cancelled socket
            # itself must accept a fresh input, distinct response and exact
            # answer, with the same parser fencing old response/item output.
            recovery=Probe(changed)
            await sa.turn("只输出这个新的完整校验码，不要添加字符："+markers[2],markers[2],probe=recovery)
            req(recovery.response_id not in (a.response_id,b.response_id),
                "c03_recovery_reused_response")
            ev.checks.update(cancelled_session_recovered=True,distinct_recovery_response=True)


def safe_independent_block(result):
    """Continue All only after a known evidence gap and confirmed cleanup.

    Not an exception to fail-fast for actual errors or incomplete resources.
    """
    if result["status"] != "BLOCKED" or result["reason"] not in {
            "c03_active_overlap_not_observed","c03_cancel_ack_not_observed",
            "c03_cancel_overlap_not_observed","c03_peer_output_after_cancel_not_observed",
            "c03_output_cap_unconfirmed"}:
        return False
    attempts=result["attempts"]
    if (result["server_errors"] or result["checks"].get("cleanup_late_response_observed")
            or attempts["connections"]!=2 or attempts["ready_connections"]!=2
            or attempts["graceful_close_attempts"]!=2 or attempts["graceful_close_acks"]!=2):
        return False
    if result["reason"]=="c03_output_cap_unconfirmed":
        return attempts["input_turns"]==attempts["response_creates"]==0
    turns=result["turns"]
    return (attempts["input_turns"]==attempts["response_creates"]==2==len(turns)
            and result["events"].get("response.created")==result["events"].get("response.done")==2
            and all(t["status"] in ("completed","cancelled") and t["expected_answer_matched"] for t in turns))
