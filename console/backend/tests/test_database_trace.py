import asyncio
from datetime import timedelta

import pytest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.access import now
from app.mcp_executor import ToolRoute
from app.mcp_trace import CallObservation
from app.models import RealtimeResponse, RealtimeSession
from app.performance import Collector, TraceWriter, SEMANTIC_PREFLIGHT_EVENT
from tests.test_access import change, profile, setup, signin

A="a"*64
B="b"*64


def sample(ref, first, finish=None):
    values={"omni_observed_submit_ms":0,"omni_observed_first_ms":first,
            "omni_llm_input_tokens":10,"omni_llm_output_tokens":5,
            "secret":"private"}
    if finish is not None:
        values["omni_observed_finish_ms"]=finish
    return {"vllm_omni":{"stage_metrics":{"1":{"omni_observed_submit_ms":999}},
        "omniduplex_request_trace":{"request_ref":ref,"stages":{"1":values}}}}


def test_independent_request_clocks_and_gateway_anchors():
    output=[]
    tick=[0.0]
    c=Collector("session",output.append,clock=lambda:tick[0])
    def send(kind,at,**fields):
        tick[0]=at
        c.observe({"type":kind,**fields})
    send("input_audio_buffer.speech_stopped",1,item_id="private-input")
    send("conversation.item.input_audio_transcription.completed",1.2,item_id="private-input",
         transcript="private-text")
    send("response.created",1.3,input_item_id="private-input",response={"id":"private-rid"})
    send("response.output_text.delta",1.4,response_id="private-rid",delta="private-output",metadata=sample(A,12))
    send("response.output_audio.delta",1.6,response_id="private-rid",delta="AAAAAA==",metadata=sample(B,40))
    send("response.output_audio.delta",1.7,response_id="private-rid",delta="AAAAAA==",metadata=sample(A,90,100))
    send("response.done",2,response={"id":"private-rid","status":"completed","metadata":sample(B,70,80)})
    row=output[-1][1]
    detail=row["trace_detail"]
    assert detail["gateway"]=={"input_ms":200,"endpoint_ms":0,"response_created_ms":300,
        "first_text_ms":400,"first_audio_ms":600,"response_end_ms":1000}
    assert (row["ttft_ms"],row["ttfa_ms"],row["endpoint_to_audio_ms"])==(200,400,600)
    assert row["input_tokens"] is None  # No full response usage for multiple native requests.
    assert row["stages"]["1"]["omni_observed_submit_ms"]==999
    a,b=detail["native_requests"]
    assert a["request_ref"]==c.ref("native_request",A)
    assert b["request_ref"]==c.ref("native_request",B)
    assert a["stages"]["1"]["omni_observed_first_ms"]==12
    assert a["stages"]["1"]["omni_observed_finish_ms"]==100
    assert b["stages"]["1"]["omni_observed_first_ms"]==40
    assert b["stages"]["1"]["omni_observed_finish_ms"]==80
    assert "private" not in str(row) and A not in str(row)

    send("response.created",3,response={"id":"unlinked"})
    for i in range(1,11):
        send("response.speak",3+i*.01,response_id="unlinked",metadata=sample(f"{i:064x}",i))
    c.close()
    row=output[-1][1]
    assert row["status"]=="incomplete"
    assert row["trace_detail"]["native_requests_truncated"]
    assert len(row["trace_detail"]["native_requests"])==8
    assert row["trace_detail"]["gateway"]["input_ms"] is None
    assert row["trace_detail"]["gateway"]["first_audio_ms"] is None



def test_accepted_semantic_preflight_observations_only_follow_the_owned_input_once():
    for remote in (False, True):
        rows = []
        c = Collector("session", rows.append)
        def speech(item, at):
            c.observe({"type": "conversation.item.input_audio_transcription.completed", "item_id": item,
                       "transcript": "private"}, at)
        def create(rid, item, at):
            c.observe({"type": "response.created", "input_item_id": item, "response": {"id":rid}}, at)
        def done(rid, at, status="completed", metadata=None):
            c.observe({"type": "response.done", "response":{"id":rid,"status":status,
                        "metadata":metadata or {}}}, at)
        speech("old", 1)
        create("old-response", "old", 1.1)
        done("old-response", 2, "cancelled")
        speech("accepted", 3)
        asr={"omni_observed_submit_ms":0,"omni_observed_finish_ms":63.5}
        if remote:
            asr.update(omni_api_asr_completed=True,omni_api_asr_total_ms=63.5)
        event={"type":SEMANTIC_PREFLIGHT_EVENT, "event":{
            "type":"omniduplex.semantic_preflight.observed","input_item_id":"accepted","requests":[
            {"request_ref":A,"submit_age_ms":115,"stages":{"0":asr}},
            {"request_ref":B,"submit_age_ms":46.5,"stages":{"1":{"omni_observed_submit_ms":0,"omni_observed_finish_ms":36.5}}}]}}
        c.observe(event,3.01)
        c.observe(event,3.01)  # retransmission is not another probe
        create("new-response","accepted",3.02)
        # The LLM output is its own valid request; prior probes must not change
        # response usage fallback or Gateway latency.
        llm_ref="c"*64
        c.observe({"type":"response.output_text.delta","response_id":"new-response","delta":"reply"},3.06)
        done("new-response",4,metadata=sample(llm_ref,12,30))
        row=rows[-1][1]
        requests=row["trace_detail"]["native_requests"]
        assert [r["request_ref"] for r in requests]==[c.ref("native_request",x) for x in (A,B,llm_ref)]
        assert [next(iter(r["stages"])) for r in requests[:2]]==["0","1"]
        assert requests[0]["preflight_offset_ms"] == pytest.approx(-105)
        assert requests[1]["preflight_offset_ms"] == pytest.approx(-36.5)
        assert requests[0]["stages"]["0"]["omni_observed_finish_ms"]==63.5
        assert requests[1]["stages"]["1"]["omni_observed_finish_ms"]==36.5
        assert bool(requests[0]["stages"]["0"].get("omni_api_asr_completed"))==remote
        assert row["ttft_ms"]==60 and row["ttfa_ms"] is None
        assert (row["input_tokens"],row["output_tokens"])==(10,5)
        assert not row["trace_detail"]["native_requests_truncated"]
        # Old reply, later tool continuation same input, and next normal turn:
        # never take the same probe metadata twice.
        assert rows[0][1]["trace_detail"]["native_requests"]==[]
        c.observe(event,4.01)
        create("continuation","accepted",4.02)
        done("continuation",4.1)
        assert rows[-1][1]["trace_detail"]["native_requests"]==[]
        speech("ordinary",5)
        create("ordinary-response","ordinary",5.1)
        done("ordinary-response",6)
        assert rows[-1][1]["trace_detail"]["native_requests"]==[]


def test_semantic_preflight_rejects_missing_or_ambiguous_inputs_and_invalid_observation():
    c=Collector("session", lambda value: output.append(value))
    output=[]
    def payload(item, stage="0"):
        return {"type":SEMANTIC_PREFLIGHT_EVENT,"event":{
            "type":"omniduplex.semantic_preflight.observed","input_item_id":item,"requests":[
            {"request_ref":A,"stages":{stage:{"omni_observed_submit_ms":0,"omni_observed_finish_ms":50}}}]}}
    c.observe(payload("not-accepted")) # no observed final transcript
    assert not c.preflight_pending
    c.observe({"type":"conversation.item.input_audio_transcription.completed","item_id":"accepted","transcript":"words"})
    c.observe(payload("accepted","2")) # cannot introduce LLM observation
    assert not c.preflight_pending
    c.observe(payload("accepted"))
    c.observe({"type":"response.created","response":{"id":"r"},"input_item_id":"accepted"})
    c.observe({"type":"response.output_text.delta","response_id":"r","input_item_id":"different","delta":"reply"})
    c.observe({"type":"response.done","response":{"id":"r","status":"completed"}})
    assert output[-1][1]["input_ref"] is None
    assert output[-1][1]["trace_detail"]["native_requests"]==[]
    c.observe({"type":"response.created","response":{"id":"r2"},"input_item_id":"new"})
    c.observe({"type":"response.done","response":{"id":"r2","status":"completed"}})
    assert output[-1][1]["trace_detail"]["native_requests"]==[]


def test_tool_only_response_retains_originating_native_snapshot():
    output = []
    c = Collector("session", output.append)
    c.observe({"type": "response.created", "response": {"id": "tool-response"}})
    c.observe({"type": "response.function_call_arguments.done", "response_id": "tool-response",
               "call_id": "private-call", "arguments": '{"secret":"private"}',
               "metadata": sample(A, 12, 20)})
    c.observe({"type": "response.done", "response": {"id": "tool-response", "status": "completed"}})
    row = output[-1][1]
    assert row["ttft_ms"] is None and row["ttfa_ms"] is None
    assert row["trace_detail"]["native_requests"] == [
        {"request_ref": c.ref("native_request", A), "stages": {"1": {
            "omni_observed_submit_ms": 0, "omni_observed_first_ms": 12,
            "omni_observed_finish_ms": 20, "omni_llm_input_tokens": 10,
            "omni_llm_output_tokens": 5}}}]
    assert row["id"] == c.ref("response", "tool-response")
    assert "private" not in str(row) and A not in str(row)

    c.observe({"type": "response.created", "response": {"id": "mixed-response"}})
    c.observe({"type": "response.output_text.delta", "response_id": "mixed-response",
               "delta": "spoken prefix", "metadata": sample(B, 30, 50)})
    c.observe({"type": "response.function_call_arguments.done", "response_id": "mixed-response",
               "metadata": sample(A, 10, 15)})
    c.observe({"type": "response.done", "response": {"id": "mixed-response", "status": "completed"}})
    row = output[-1][1]
    assert {x["request_ref"] for x in row["trace_detail"]["native_requests"]} == {
        c.ref("native_request", A), c.ref("native_request", B)}
    assert row["input_tokens"] is None


@pytest.mark.parametrize("history", [False, True])
@pytest.mark.parametrize("case", ["silent", "text", "audio", "tool", "error", "failed", "cancelled", "conflict", "unknown", "final_text", "output_item", "content_part", "second_no", "missing_ref"])
def test_silent_judge_lifecycle_does_not_create_ghost_response(history, case):
    events=[]
    c=Collector("session",events.append,history=history)
    c.observe({"type":"response.created","response":{"id":"r"}},1)
    c.observe({"type":"conversation.item.input_audio_transcription.completed","item_id":"u","transcript":"private"},1.1)
    c.observe({"type":"response.listen","response":{"id":"r","status":"listening","metadata":{
        "reason":"response_judge","model_listen":case!="unknown","vllm_omni":{
            "listen_source":"response_judge","omniduplex_input_item_id":"u",
            "stage_metrics":{"1":{"omni_observed_submit_ms":12,"omni_observed_finish_ms":49}}}}}},1.15)
    if case=="text":
        c.observe({"type":"response.output_text.delta","response_id":"r","delta":"nonempty"},1.16)
    elif case=="audio":
        c.observe({"type":"response.output_audio.delta","response_id":"r","delta":"AAAAAA=="},1.16)
    elif case=="tool":
        c.observe({"type":"response.function_call_arguments.done","response_id":"r"},1.16)
    elif case=="error":
        c.observe({"type":"error"},1.16)
    elif case=="conflict":
        c.observe({"type":"response.output_item.done","response_id":"r","input_item_id":"other"},1.16)
    elif case=="output_item":
        c.observe({"type":"response.output_item.done","response_id":"r","item":{"type":"message","content":[{"type":"output_text","text":"real"}]}},1.16)
    elif case=="content_part":
        c.observe({"type":"response.content_part.done","response_id":"r","part":{"type":"output_audio","transcript":"real"}},1.16)
    elif case=="second_no":
        c.observe({"type":"conversation.item.input_audio_transcription.completed","item_id":"other","transcript":"different"},1.16)
        c.observe({"type":"response.listen","response":{"id":"r","metadata":{"reason":"response_judge","model_listen":True,
            "vllm_omni":{"omniduplex_input_item_id":"other"}}}},1.17)
    elif case=="missing_ref":
        c.observe({"type":"response.listen","response":{"id":"r","metadata":{"reason":"response_judge","model_listen":True}}},1.16)
    done={"id":"r","status":case if case in ("failed","cancelled") else "completed","output":[
        {"type":"message","role":"assistant","content":[{"type":"output_audio","transcript":""}]}]}
    if case=="final_text":
        done["output"][0]["content"]=[{"type":"output_text","text":"real answer"}]
    c.observe({"type":"response.done","response":done},1.2)
    c.observe({"type":"response.done","response":done},1.21)
    assert len([row for kind,row in events if kind=="judge"])==int(history)*(2 if case=="second_no" else 1)
    rows=[row for kind,row in events if kind=="response"]
    assert len(rows)==int(case!="silent")
    c.observe({"type":"response.created","response":{"id":"real"}},2)
    c.observe({"type":"response.done","response":{"id":"real","status":"completed"}},2.1)
    assert len([row for kind,row in events if kind=="response"])==int(case!="silent")+1


@pytest.mark.parametrize("logs_enabled", ["0", "1"])
def test_local_trace_database_history_and_response_mcp_filter(setup,monkeypatch,logs_enabled):
    monkeypatch.setenv("OMNI_OTEL_ENABLED",logs_enabled)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT","http://127.0.0.1:1/unavailable")
    admin,member=signin(setup,"owner"),signin(setup,"member")
    assert change(admin,profile(member),"approve").is_success
    pending=signin(setup,"pending")
    engine=create_engine(setup.database_url.get_secret_value())
    stamp=now()
    try:
        with Session(engine) as db,db.begin():
            for sid,uid in (("own",profile(member)["id"]),("other",profile(admin)["id"])):
                db.add(RealtimeSession(id=sid,user_id=uid,app_id="historical",app_version=1,source="browser",
                    model="cascade",trace_enabled=True,mcp_trace_enabled=True,started_at=stamp))
            db.flush()
            db.add(RealtimeResponse(id="f"*64,session_id="own",status="completed",
                started_at=stamp-timedelta(seconds=1),ended_at=stamp,stages={}))
        async def record():
            writer=TraceWriter(engine,"own")
            for i,ref in enumerate((A,B)):
                rid=f"private-{i}"
                writer.observe({"type":"conversation.item.input_audio_transcription.completed","item_id":"shared-input","transcript":"private text"})
                writer.observe({"type":"response.created","input_item_id":"shared-input","response":{"id":rid}})
                writer.observe({"type":"response.speak","response_id":rid,"metadata":sample(ref,10,20)})
                obs=CallObservation(writer.enqueue,"own",f"{i+1:032x}",
                    ToolRoute(name="test__lookup", remote_name="lookup", label="test",
                              tool_id="tool_1", server_id="server_1", server_version=1),rid)
                obs.enter()
                obs.finish("completed")
                writer.observe({"type":"response.done","response":{"id":rid,"status":"completed"}})
            await writer.close()
            assert not writer.dropped
        asyncio.run(record())
        root="/api/me/sessions/own"
        history=member.get(root+"/responses")
        assert history.is_success,history.text
        items=history.json()["items"]
        assert len(items)==3
        assert next(r for r in items if r["id"]=="f"*64)["trace_detail"] is None
        for row in (r for r in items if r["id"]!="f"*64):
            assert len(row["trace_detail"]["native_requests"])==1
            result=member.get(root+"/mcp-calls",params={"response_ref":row["id"]})
            assert result.is_success,result.text
            assert result.json()["total"]==1
            assert result.json()["items"][0]["response_ref"]==row["id"]
            assert admin.get(root+"/mcp-calls",params={"response_ref":row["id"]}).is_success
        linked_rows=[r for r in items if r["id"]!="f"*64]
        query={"input_ref":linked_rows[0]["input_ref"]}
        round=member.get(root+"/history-round",params=query)
        assert round.is_success, round.text
        group=round.json()
        assert group["group_id"]=="input:"+query["input_ref"] and group["complete"]
        assert {r["id"] for r in group["responses"]}=={r["id"] for r in linked_rows}
        assert len(group["calls"])==2 and len(group["messages"])==1
        assert member.get(root+"/history-round",params={"response_ref":linked_rows[1]["id"]}).json()==group
        shared_text=admin.get(root+"/history-round",params=query)
        assert shared_text.is_success and shared_text.json()==group
        assert pending.get(root+"/history-round",params=query).status_code==403
        assert member.get(root+"/history-round").status_code==422
        assert member.get(root+"/history-round",params={**query,"response_ref":linked_rows[0]["id"]}).status_code==422
        assert member.get("/api/me/sessions/other/history-round",params=query).json()["responses"]==[]
        assert member.get(root+"/mcp-calls").json()["total"]==2
        assert member.get(root+"/mcp-calls",params={"response_ref":"f"*64}).json()["total"]==0
        assert member.get(root+"/mcp-calls",params={"response_ref":"e"*64}).status_code==404
        assert member.get(root+"/mcp-calls",params={"response_ref":"bad"}).status_code==422
        assert member.get("/api/me/sessions/other/responses").is_success
        assert pending.get(root+"/mcp-calls").status_code==403
        assert "private-" not in history.text and "secret" not in history.text
        with Session(engine) as db:
            assert len(db.scalars(select(RealtimeResponse).where(RealtimeResponse.session_id=="own")).all())==3
        # Oversize groups are explicitly incomplete, never a partial metric.
        with Session(engine) as db, db.begin():
            db.add_all([RealtimeResponse(id=f"{i+1:064x}",session_id="own",input_ref="a"*64,
                status="completed",started_at=stamp,ended_at=stamp,stages={}) for i in range(65)])
        cap=member.get(root+"/history-round",params={"input_ref":"a"*64}).json()
        assert not cap["complete"] and cap["responses"]==cap["calls"]==cap["messages"]==[]
    finally:
        engine.dispose()


@pytest.mark.parametrize("outcome", ["reply", "ignore", "fallback"])
def test_text_preflight_isolated_from_previous_reply_and_tool_continuation(outcome):
    rows, live = [], []
    c = Collector("session", rows.append, history=True, browser=True, latency=live.append)
    c.observe({"type":"response.created", "response":{"id":"old"}, "input_item_id":"prior"}, 1)
    c.upload({"type":"conversation.item.create", "item":{"type":"message", "role":"user", "id":"typed",
              "content":[{"type":"input_text", "text":"private"}]}}, 2)
    event = {"type":SEMANTIC_PREFLIGHT_EVENT, "event":{"type":"omniduplex.semantic_preflight.observed",
        "input_item_id":"typed", "text_outcome":outcome, "requests":[{"request_ref":A, "submit_age_ms":35,
        "stages":{"1":{"omni_observed_submit_ms":0, "omni_observed_finish_ms":31.4,
                       "omni_llm_output_tokens":456, "secret":"private"}}}]}}
    for changes in ({"input_item_id":"prior"}, {"text_outcome":None}, {"text_outcome":"invalid"},
                    {"requests":[{"request_ref":A, "stages":{"0":{"omni_observed_submit_ms":0,
                        "omni_observed_finish_ms":123}}}]}):
        c.observe({**event, "event":{**event["event"], **changes}}, 2.04)
    assert not c.preflight_seen and not live
    assert c.observe(event, 2.04) == {(A, "1")}
    assert c.observe(event, 2.05) is None
    c.observe({"type":"response.done", "response":{"id":"old","status":"cancelled"}}, 2.06)
    assert rows[-1][1]["trace_detail"]["native_requests"] == []
    expected = {"request_ref":c.ref("native_request", A), "preflight_offset_ms":pytest.approx(5),
                "stages":{"1":{"omni_observed_submit_ms":0, "omni_observed_finish_ms":31.4}}}
    if outcome == "ignore":
        assert live == [{"type":"console.performance.ignored", "input_item_id":"typed", "session_id":"session",
                         "native_request":expected}]
        assert [r["native_request"] for kind,r in rows if kind=="judge"] == [expected]
        assert not c.preflight_pending
        return
    assert not live
    for rid in ("new", "continuation"):
        c.observe({"type":"response.created","response":{"id":rid},"input_item_id":"typed"},2.07)
        c.observe({"type":"response.output_text.delta","response_id":rid,"delta":"reply"},2.087)
        c.observe({"type":"response.done","response":{"id":rid,"status":"completed"}},2.15)
        row=rows[-1][1]
        assert row["ttft_ms"]==87 and row["output_tokens"] is None
        assert row["trace_detail"]["native_requests"] == ([expected] if rid=="new" else [])


def test_text_fallback_submit_only_cannot_become_an_ignored_or_completed_judge():
    rows = []
    c = Collector("session", rows.append)
    c.upload({"type":"conversation.item.create", "item":{"type":"message", "role":"user", "id":"typed",
              "content":[{"type":"input_text", "text":"private"}]}}, 1)
    data = {"type":"omniduplex.semantic_preflight.observed","input_item_id":"typed",
            "requests":[{"request_ref":A, "submit_age_ms":1000, "stages":{"1":{"omni_observed_submit_ms":0}}}]}
    for outcome in ("reply", "ignore", "fallback"):
        c.observe({"type":SEMANTIC_PREFLIGHT_EVENT,"event":dict(data, text_outcome=outcome)},2.01)
        if outcome != "fallback":
            assert not c.preflight_seen
    c.observe({"type":"response.created","response":{"id":"r"},"input_item_id":"typed"},2.1)
    c.observe({"type":"response.done","response":{"id":"r","status":"completed"}},2.3)
    request, = rows[-1][1]["trace_detail"]["native_requests"]
    assert request["preflight_offset_ms"] == pytest.approx(10)
    assert request["stages"] == {"1":{"omni_observed_submit_ms":0}}
