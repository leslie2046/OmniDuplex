import asyncio
import json
from types import SimpleNamespace
from datetime import timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.access import now
from app.models import RealtimeSession
from app.performance import Collector, TraceWriter, merge_stages
from tests.test_access import change, profile, setup, signin


def test_remote_asr_observation_is_typed_and_request_local():
    output = []
    c = Collector("session", output.append)
    c.observe({"type":"response.created","response":{"id":"r"}})
    snapshot = {"0":{"omni_api_asr_completed":True,"omni_api_asr_total_ms":250,
                      "omni_observed_submit_ms":0,"omni_observed_finish_ms":250,
                      "transcript":"private"},"1":{"omni_observed_submit_ms":300,
                      "omni_api_asr_completed":True,"omni_api_asr_total_ms":300}}
    c.observe({"type":"response.done","response":{"id":"r","status":"completed",
        "metadata":{"vllm_omni":{"omniduplex_request_trace":{"request_ref":"a"*64,"stages":snapshot}}}}})
    row = output[-1][1]["trace_detail"]["native_requests"][0]["stages"]
    assert row["0"]["omni_api_asr_total_ms"] == 250 and row["0"]["omni_api_asr_completed"] is True
    assert row["1"] == {"omni_observed_submit_ms":300}
    assert "private" not in str(row)
    for invalid in (True, -1, 60001, float("inf")):
        result = {}
        merge_stages(result, {"0":{"omni_api_asr_completed":True,"omni_api_asr_total_ms":invalid}})
        assert result == {"0":{}}

def test_observed_metrics_and_privacy():
    events = []
    tick = [0.0]
    c = Collector("session", events.append, clock=lambda: tick[0])
    def send(kind, t, **fields):
        tick[0] = t
        c.observe({"type": kind, **fields})
    send("session.updated", 0)
    send("session.created", 0)
    send("input_audio_buffer.speech_stopped", 1, item_id="secret-input")
    send("conversation.item.input_audio_transcription.completed", 1.5,
         item_id="secret-input", transcript="secret-transcript")
    send("response.created", 1.6, response={"id": "secret-response",
         "metadata": {"duplex_event": {"input_item_id": "secret-input"}}})
    send("response.output_text.delta", 1.7, response_id="secret-response", delta="secret-text")
    send("response.output_audio.delta", 1.8, response_id="secret-response", delta="invalid")
    send("response.output_audio.delta", 2, response_id="secret-response", delta="AAAAAA==")
    send("response.output_text.delta", 2.1, response_id="secret-response", delta="second")
    send("response.done", 2.5, response={"id": "secret-response", "status": "completed",
         "metadata": {"vllm_omni": {"stage_metrics": {"0": {
             "omni_observed_submit_ms": 0, "omni_observed_finish_ms": 30,
             "private": "secret-private"}, "1": {"omni_llm_input_tokens": 10,
             "omni_llm_output_tokens": 5, "omni_observed_finish_ms": 100},
             "2": {"omni_observed_first_ms": -1}}}}})
    send("response.done", 2.6, response={"id": "secret-response", "status": "completed"})
    assert [kind for kind, _ in events] == ["ready", "response"]
    row = events[1][1]
    assert (row["ttft_ms"], row["ttfa_ms"], row["endpoint_to_audio_ms"]) == (200, 500, 1000)
    assert (row["input_tokens"], row["output_tokens"], row["token_source"]) == (10, 5, "native_stage")
    assert row["origin"] == "asr"
    assert "secret-" not in str(row)
    assert row["stages"]["2"] == {}

    send("response.created", 3, response={"id": "unlinked"})
    send("response.output_text.delta", 3.1, response_id="unlinked", delta="secret")
    send("response.done", 3.2, response={"id": "unlinked", "status": "cancelled"})
    assert events[-1][1]["ttft_ms"] is None
    assert events[-1][1]["input_ref"] is None


def test_native_link_can_arrive_late_and_conflicting_inputs_fail_closed():
    events = []
    tick = [0.0]
    c = Collector("session", events.append, clock=lambda: tick[0])
    def send(kind, stamp, **fields):
        tick[0] = stamp
        c.observe({"type":kind, **fields})
    for key,time in (("older-item",1.2),("newer-item",1.5)):
        send("input_audio_buffer.speech_stopped", time-.1,item_id=key)
        send("conversation.item.input_audio_transcription.completed",time,item_id=key,transcript="private")
    send("response.created",1.6,response={"id":"known"})
    send("response.output_text.delta",1.7,response_id="known",delta="private",
         metadata={"vllm_omni":{"omniduplex_input_item_id":"older-item"}})
    send("response.output_audio.delta",1.8,response_id="known",delta="AAAAAA==")
    send("response.done",1.9,response={"id":"known","status":"completed"})
    first=events[-1][1]
    assert first["input_ref"] == c.ref("input","older-item")
    assert (first["ttft_ms"],first["ttfa_ms"],first["endpoint_to_audio_ms"]) == (500,600,700)
    assert "older-item" not in repr(first)
    send("response.created",2,response={"id":"conflicting"},input_item_id="older-item")
    send("response.output_text.delta",2.1,response_id="conflicting",delta="private",
         metadata={"vllm_omni":{"omniduplex_input_item_id":"newer-item"}})
    send("response.done",2.2,response={"id":"conflicting","status":"completed"})
    second=events[-1][1]
    assert second["input_ref"] is None and second["ttft_ms"] is None
    send("response.created",2.3,response={"id":"unknown"})
    send("response.output_text.delta",2.4,response_id="unknown",delta="private")
    send("response.done",2.5,response={"id":"unknown","status":"completed"})
    assert events[-1][1]["input_ref"] is None


def test_trace_persistence_scope_and_dashboard(setup):
    admin = signin(setup, "owner")
    member = signin(setup, "member")
    assert change(admin, profile(member), "approve").is_success
    app = member.post("/api/me/apps", json={"name": "voice", "model": "cascade"}).json()
    own = admin.post("/api/me/apps", json={"name": "admin", "model": "minicpm-o"}).json()
    uid = profile(member)["id"]
    stamp = now()
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            db.add_all([
                RealtimeSession(id="ses_observed", user_id=uid, app_id=app["id"],
                                app_version=1, source="browser", model="cascade",
                                trace_enabled=True, started_at=stamp, ended_at=stamp + timedelta(seconds=5)),
                RealtimeSession(id="ses_legacy", user_id=uid, app_id=app["id"], app_version=1, source="browser"),
                RealtimeSession(id="ses_other", user_id=profile(admin)["id"], app_id=own["id"],
                                app_version=1, source="browser"),
            ])

        async def record():
            writer = TraceWriter(engine, "ses_observed", browser=True)
            tick = [0.0]
            writer.collector.clock = lambda: tick[0]
            writer.observe({"type": "session.updated"})
            writer.observe({"type": "conversation.item.input_audio_transcription.completed",
                            "item_id": "ignored", "transcript": "ignored input"})
            listen = {"type": "response.listen", "response": {"metadata": {"vllm_omni": {
                "listen_source": "response_judge", "omniduplex_input_item_id": "ignored",
                "stage_metrics": {"1": {"omni_observed_submit_ms": 100, "omni_observed_finish_ms": 172}}}}}}
            listen["response"]["metadata"]["vllm_omni"]["omniduplex_request_trace"] = {
                "request_ref": "f" * 64,
                "stages": {"1": {"omni_observed_submit_ms": 100, "omni_observed_finish_ms": 172}}}
            writer.upload({"type": "conversation.item.create", "item": {
                "id": "user-input", "type": "message", "role": "user",
                "content": [{"type": "input_text", "text": "private query"}]}})
            writer.observe(listen)
            writer.observe({**listen, "input_item_id": "user-input"})
            ignored_events = writer.drain_latency()
            assert len(ignored_events) == 1
            assert ignored_events[0]["type"] == "console.performance.ignored"
            assert ignored_events[0]["input_item_id"] == "ignored"
            assert ignored_events[0]["native_request"]["request_ref"] == writer.collector.ref("native_request", "f" * 64)
            for i in range(2):
                rid = "response-" + str(i)
                writer.observe({"type": "response.created", "input_item_id": "user-input",
                                "response": {"id": rid}})
                tick[0] = .1 + i
                writer.observe({"type": "response.output_audio.delta", "response_id": rid, "delta": "AAAAAA=="})
                writer.observe({"type": "response.done", "response": {
                    "id": rid, "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 5}}})
            assert len(writer.drain()) == 2
            await writer.close()
            assert not writer.dropped

        asyncio.run(record())
        url = "/api/me/sessions/ses_observed/responses"
        history = member.get("/api/me/sessions/ses_observed/messages").json()["items"]
        decisions = {m["content"]:m.get("ignored_judge") for m in history}
        assert decisions["private query"] is None
        assert decisions["ignored input"]["duration_ms"] == 72
        assert decisions["ignored input"]["native_request"]["stages"] == {
            "1": {"omni_observed_submit_ms": 100, "omni_observed_finish_ms": 172}}
        assert len(decisions["ignored input"]["native_request"]["request_ref"]) == 64
        page = member.get(url)
        assert page.status_code == 200
        data = page.json()
        assert data["total"] == 2 and data["ready_at"] and data["model"] == "cascade"
        assert data["items"][0]["input_ref"] == data["items"][1]["input_ref"]
        assert "private query" not in page.text and "user-input" not in page.text
        assert admin.get(url).status_code == 200
        assert member.get("/api/me/sessions/ses_other/responses").json()["items"] == []
        assert member.get("/api/me/sessions/ses_legacy/responses").json()["trace_enabled"] is False
        stats = member.get("/api/me/dashboard", params={"app_id": app["id"]})
        assert stats.status_code == 200, stats.text
        data = stats.json()
        assert data["sessions"] == 2
        assert data["responses"] == 2 and data["linked_inputs"] == 1
        assert data["input_tokens"] == 20 and data["output_tokens"] == 10
        assert data["token_samples"] == 2 and data["ttfa_samples"] == 1
        assert data["avg_ttfa_ms"] == 100
        assert data["ready_sessions"] == data["measured_attempts"] == 1
    finally:
        engine.dispose()


def test_history_content_limits_and_terminal_only_reply():
    from app.session_history import LIMIT
    output = []
    collector = Collector("session", output.append, history=True)
    collector.observe({"type":"conversation.item.input_audio_transcription.completed","transcript":"unlinked"})
    collector.observe({"type":"response.created","response":{"id":"wire"}})
    collector.observe({"type":"response.done","response":{"id":"wire","status":"completed","output":[
        {"type":"function_call","arguments":"private"},
        {"type":"message","role":"system","content":[{"type":"text","text":"private"}]},
        {"type":"message","role":"assistant","content":[{"type":"output_text","text":"a"*(LIMIT+1)}]}
    ]}})
    messages = [v for kind,v in output if kind=="message"]
    assert [m["content"] for m in messages] == ["unlinked","a"*LIMIT+"…（已截断）"]
    assert output[-1][1]["input_ref"] is None
    assert "content" not in output[-1][1]
    assert "private" not in str(output)


def test_partial_reply_kept_on_close_without_duplicate_final_text():
    output = []
    collector = Collector("session", output.append, history=True)
    collector.observe({"type":"response.created","response":{"id":"wire"}})
    collector.observe({"type":"response.output_text.delta","response_id":"wire","delta":"hello"})
    collector.observe({"type":"response.output_text.done","response_id":"wire","text":"hello world"})
    collector.close()
    assert output[0][0]=="message" and output[0][1]["content"]=="hello world"
    assert output[1][1]["status"]=="incomplete"


def test_tool_only_and_multiple_followups_have_one_input_without_playback_offers():
    rows = []
    tick = [0.]
    collector = Collector("session", rows.append, browser=True, clock=lambda:tick[0])
    collector.upload({"type":"conversation.item.create","item":{"id":"typed-private","type":"message",
        "role":"user","content":[{"type":"input_text","text":"test"}]}})
    hint = {"vllm_omni":{"omniduplex_input_item_id":"typed-private"}}
    for i in range(3):
        rid = "private-response-"+str(i)
        tick[0] += 1
        collector.observe({"type":"response.created","response":{"id":rid}})
        collector.observe({"type":"response.output_text.delta","response_id":rid,"delta":"\n\n"})
        if i < 2:
            collector.observe({"type":"response.function_call_arguments.done","response_id":rid,"metadata":hint})
        else:
            collector.observe({"type":"response.output_text.delta","response_id":rid,"delta":"ok","metadata":hint})
        collector.observe({"type":"response.done","response":{"id":rid,"status":"completed"}})
        row = rows[-1][1]
        assert row["input_ref"] == collector.ref("input","typed-private")
        assert row["origin"] == "text" and row["ttft_ms"] == (3000 if i==2 else None)
        assert "private" not in repr(row)
        live = TraceWriter.live_event(SimpleNamespace(collector=collector), row)
        assert live["console_response_id"] == rid and "playback_response_id" not in live


def test_authoritative_latency_uses_receive_tick_and_done_fallback():
    events, live = [], []
    c = Collector("session", events.append, clock=lambda: 100.0, latency=live.append)
    c.observe({"type":"conversation.item.input_audio_transcription.completed","item_id":"i","transcript":" "}, 1)
    c.observe({"type":"conversation.item.input_audio_transcription.completed","item_id":"i","transcript":"hello"}, 2)
    c.observe({"type":"response.created","response":{"id":"r"},"input_item_id":"i"}, 2.1)
    c.observe({"type":"response.function_call_arguments.delta","response_id":"r","delta":"private"}, 2.2)
    c.observe({"type":"response.output_text.delta","response_id":"r","delta":" "}, 2.3)
    c.observe({"type":"response.output_text.done","response_id":"r","text":"reply"}, 2.4)
    c.observe({"type":"response.output_audio.delta","response_id":"r","delta":"invalid"}, 2.5)
    c.observe({"type":"response.output_audio.delta","response_id":"r","delta":"AAAAAA=="}, 2.6)
    c.observe({"type":"response.output_text.delta","response_id":"r","delta":"later"}, 2.7)
    assert [(x["ttft_ms"],x["ttfa_ms"]) for x in live] == [(400,None),(400,600)]
    c.observe({"type":"response.done","response":{"id":"r","status":"completed"}}, 3)
    assert events[-1][1]["ttft_ms"] == 400 and events[-1][1]["ttfa_ms"] == 600


def test_completed_round_keeps_cancelled_prefix_and_filters_by_last_end(setup):
    from sqlalchemy import select
    from app.turn_latency import completed_turn_latency
    from app.models import RealtimeResponse
    member = signin(setup, "owner")
    app = member.post("/api/me/apps", json={"name":"round metrics","model":"cascade"}).json()
    uid = profile(member)["id"]
    stamp = now()
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            db.add(RealtimeSession(id="ses_turn_test", user_id=uid, app_id=app["id"],
                app_version=1, source="browser", model="cascade", trace_enabled=True, started_at=stamp-timedelta(days=1)))
            db.flush()
            def record(id, group, status, offset, ttft, ttfa, pending=False):
                return RealtimeResponse(id=id,session_id="ses_turn_test",input_ref=group,status=status,
                    started_at=stamp+timedelta(seconds=offset-1),ended_at=stamp+timedelta(seconds=offset),
                    ttft_ms=ttft,ttfa_ms=ttfa,trace_detail={"turn_pending":pending})
            db.add_all([record("prefix","same","cancelled",-1,90,120),
                record("continuation","same","completed",1,800,900),
                record("waiting","pending","completed",2,20,30,True),
                record("failed","bad","failed",3,10,15),
                record("missing","none","completed",4,None,None)])
            db.flush()
            scope=select(RealtimeSession.id).where(RealtimeSession.id=="ses_turn_test").subquery()
            turn=completed_turn_latency(scope)
            rows=db.execute(select(turn.c.ttft_ms,turn.c.ttfa_ms).where(turn.c.ended_at>=stamp)
                            .order_by(turn.c.ended_at)).all()
            assert [tuple(x) for x in rows] == [(90,120),(None,None)]
    finally:
        engine.dispose()


def test_api_stage_classification_is_explicit_and_bounded():
    from app.performance import merge_stages
    from omniduplex_native.tts_performance import CACHE_HIT, WS_REUSED, WS_PRECONNECTED, TEXT, AUDIO, DELAY
    obs = {CACHE_HIT:True,WS_REUSED:True,WS_PRECONNECTED:True,TEXT:12,AUDIO:112,DELAY:100}
    target={}
    merge_stages(target, {"5":{**obs,"secret":"not public"},"2":obs,
                          "0":{"omni_api_asr_completed":True,"omni_api_asr_total_ms":10,"omni_asr_streaming":False}})
    assert target["5"] == obs and not target["2"]
    assert target["0"]["omni_asr_streaming"] is False
    from app.performance_api import StageMetadata
    assert StageMetadata(stages=target).stages["5"] == obs
