#!/usr/bin/env python3
"""Bounded text-only LLM latency benchmark, using the configured API test App."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import csv
import json
import os
from pathlib import Path
import runpy
import sys
import time

P = runpy.run_path(str(Path(__file__).with_name("realtime-performance.py")))
A = runpy.run_path(str(Path(__file__).with_name("realtime-acceptance.py")))
require, Check, obj, num, describe = (P[k] for k in ("require", "Check", "obj", "num", "describe"))
METRICS = ("client_response_create_to_first_text_ms", "client_response_create_to_done_ms",
           "client_input_to_first_text_ms", "client_input_to_done_ms", "client_first_text_to_done_ms",
           "gateway_ttft_ms", "gateway_response_created_to_done_ms",
           "stage2_first_output_ms", "stage2_total_ms", "input_tokens", "output_tokens")
ROUTE = "operator_configured_not_verified"


def workload(client, round_):
    # Equal-length, distinct per peer and round; avoids an incorrectly routed
    # response passing simply because every concurrent prompt is identical.
    expected = f"基准编号{client:02d}-{round_:02d}。实时文本生成性能测试，系统已经收到请求，正在返回完整的测试结果。"
    return "请仅逐字输出以下内容，不增加引号、解释或其他文字：" + expected, expected


def evidence(trace, response, input_id):
    sid = P["ident"](trace.get("session_id"))
    require(sid and trace.get("id") == P["ref"](sid,"response",response)
            and trace.get("input_ref") == P["ref"](sid,"input",input_id)
            and trace.get("origin") == "text" and trace.get("status") == "completed",
            "unlinked_text_trace")
    require(trace.get("ttfa_ms") is None, "unexpected_audio_trace")
    rows, full = P["stage_rows"]("api",trace)
    require(set(obj(trace.get("stages"))) <= {"2"} and all(s["stage_id"] == "2" for s in rows),
            "unexpected_stage")
    require(len(rows) <= 1, "multiple_llm_requests")
    detail=obj(trace.get("trace_detail"))
    gateway=obj(detail.get("gateway"))
    result={"gateway_ttft_ms":num(trace.get("ttft_ms")),
            "gateway_response_created_to_done_ms":P["delta"](gateway.get("response_created_ms"),gateway.get("response_end_ms")),
            "stage2_first_output_ms":None,"stage2_total_ms":None,
            "token_source":"NOT_OBSERVED","input_tokens":None,"output_tokens":None,
            "metrics_status":"partial"}
    if rows:
        result.update(stage2_first_output_ms=rows[0]["first_output_ms"],stage2_total_ms=rows[0]["total_ms"])
    source=trace.get("token_source")
    pair=(trace.get("input_tokens"),trace.get("output_tokens"))
    if source in ("response_usage","native_stage") and all(type(v) is int and 0 <= v <= 10_000_000 for v in pair):
        result.update(token_source=source,input_tokens=pair[0],output_tokens=pair[1])
    if full and len(rows)==1 and rows[0]["observation"]=="complete" and result["gateway_ttft_ms"] is not None:
        result["metrics_status"]="complete"
    return result


class Client(A["Session"]):
    def __init__(self, runner, ws):
        super().__init__(runner,ws,A["Evidence"](),diagnostics=True)
        self.input_id=self.rid=self.trace=None
        self.input_sent=self.create_sent=self.first=self.done=None
        self.close_status="NOT_OBSERVED"
        self.cap=None

    async def ready_for_text(self):
        config={**A["SESSION_CONFIG"],"max_output_tokens":self.runner.args.max_output_tokens}
        await self.ready(session_config=config,expected_modalities=["text"],expected_tools=[])
        session=self.session_readback
        caps=[session[k] for k in ("max_tokens","max_output_tokens") if k in session]
        require(bool(caps) and all(type(v) is int and 0 < v <= config["max_output_tokens"] for v in caps)
                and len(set(caps))==1,"output_cap_unconfirmed")
        self.cap=caps[0]
        if "input_modalities" in session:
            require(session["input_modalities"] in (["text"],["text","audio"],["audio","text"]),"text_input_unconfirmed")
        require(session.get("tools")==[],"unexpected_session_tools")
        candidates=[d["turn_detection"] for d in (session,obj(obj(session.get("audio")).get("input"))) if "turn_detection" in d]
        require(all(v is None for v in candidates),"manual_turn_unconfirmed")

    async def send(self,kind,**fields):
        require(kind in {"session.update","session.close","conversation.item.create","response.create"},"unexpected_input")
        if kind=="conversation.item.create":
            self.input_id=fields["item"]["id"];self.input_sent=time.monotonic()
        elif kind=="response.create":
            self.create_sent=time.monotonic()
        await super().send(kind,**fields)

    async def receive(self,**kwargs):
        event=await super().receive(**kwargs)
        kind=event["type"]
        tick=time.monotonic()
        if kind=="session.closed" and kwargs.get("allow_session_closed"):
            require(event.get("session_id")==self.session_id,"foreign_session_close")
        if not kwargs.get("allow_session_closed"):
            require(A["no_tool"](event),"unexpected_tool")
            require(not kind.startswith(("input_audio_buffer.","conversation.item.input_audio_transcription.",
                                        "response.output_audio","speech_text_buffer.")),"unexpected_audio")
            require(kind!="response.speak","unexpected_audio")
            if kind=="response.created":
                self.rid=A["response_id"](event)
            elif kind=="response.output_text.delta" and self.first is None and isinstance(event.get("delta"),str) and event["delta"].strip():
                self.first=tick
            elif kind=="response.done":
                self.done=tick
            elif kind=="console.performance.response":
                require(self.rid and self.input_id and self.trace is None,"duplicate_or_unlinked_trace")
                self.trace=evidence(obj(event.get("trace")),self.rid,self.input_id)
        return event

    async def observe_tail(self,duration=.25,*,response=None,strict_items=False):
        # Reuse the strict acceptance normal response lifecycle in turn().
        # The public benchmark can retain client evidence if trace is absent.
        try:
            async with asyncio.timeout(self.runner.args.trace_grace):
                while self.trace is None:
                    event=await self.receive()
                    require(not event["type"].startswith("response.") and
                            not A["kind_is_assistant_item"](event),"late_response_event")
        except TimeoutError:
            pass
        if self.trace is not None:
            try:
                async with asyncio.timeout(.05):
                    while True:
                        event=await self.receive()
                        require(not event["type"].startswith("response.") and
                                not A["kind_is_assistant_item"](event),"late_response_event")
            except TimeoutError:
                pass

    async def measure(self,row,go):
        self.input_id=self.rid=self.trace=None
        self.input_sent=self.create_sent=self.first=self.done=None
        self.ev.turns.clear()
        prompt,expected=workload(row["client"],row["round"])
        row["reason"]="in_progress"
        try:
            await asyncio.sleep(max(0,go-time.monotonic()))
            async with asyncio.timeout(self.runner.args.timeout+self.runner.args.trace_grace):
                await self.turn(prompt,expected)
            require(self.first is not None and self.done is not None,"missing_streamed_text")
            row.update(outcome="completed",reason=None,output_cap_readback=self.cap,
                client_response_create_to_first_text_ms=P["elapsed"](self.create_sent,self.first),
                client_response_create_to_done_ms=P["elapsed"](self.create_sent,self.done),
                client_input_to_first_text_ms=P["elapsed"](self.input_sent,self.first),
                client_input_to_done_ms=P["elapsed"](self.input_sent,self.done),
                client_first_text_to_done_ms=P["elapsed"](self.first,self.done))
            if self.trace:
                row.update(self.trace)
        except Exception as exc:
            row.update(outcome="failed",reason=reason(exc))


def reason(exc):
    if isinstance(exc,A["CheckError"]):
        return exc.code
    return P["classify"](exc)


def parse(argv):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url",required=True)
    parser.add_argument("--concurrency",default="1,2,5")
    for name,default in (("repeats",1),("warmup",0),("max-turns",64),("max-run-seconds",180),("max-output-tokens",128),("timeout",30)):
        parser.add_argument("--"+name,type=int,default=default)
    parser.add_argument("--trace-grace",type=float,default=2)
    parser.add_argument("--report-dir",type=Path)
    parser.add_argument("--run",action="store_true")
    parser.add_argument("--confirm-test-target",action="store_true")
    args=parser.parse_args(argv)
    try:
        args.concurrency=[int(v) for v in args.concurrency.split(",")]
    except ValueError:
        parser.error("invalid concurrency")
    if not (1<=len(args.concurrency)<=8 and len(set(args.concurrency))==len(args.concurrency)
            and all(1<=v<=16 for v in args.concurrency) and 1<=args.repeats<=50 and 0<=args.warmup<=5
            and 1<=args.max_turns<=1000 and 10<=args.max_run_seconds<=7200
            and 1<=args.max_output_tokens<=512 and 5<=args.timeout<=120 and .1<=args.trace_grace<=10):
        parser.error("invalid benchmark bounds")
    if args.run and (not args.confirm_test_target or not args.report_dir or args.report_dir.exists()):
        parser.error("real run requires explicit confirmation and new report directory")
    return args


def plan(args):
    connections=sum(args.concurrency)
    turns=connections*(args.repeats+args.warmup)
    require(connections<=64 and turns<=args.max_turns,"turn_budget_exceeded")
    return {"profile":"api","route_identity":ROUTE,"concurrency":args.concurrency,
            "repeats":args.repeats,"warmup":args.warmup,"planned_connections":connections,
            "planned_turns":turns,"requested_max_output_tokens_per_turn":args.max_output_tokens,
            "max_run_seconds":args.max_run_seconds,"workload":"fixed_text_copy_synchronized_same_session_repeats",
            "cost_boundary":"LLM requests only on intended no-tools test App; cap request is not billing guarantee; no retry"}


async def matrix(args,key,rows):
    from contextlib import AsyncExitStack
    args.max_connections=sum(args.concurrency)
    runner=A["Runner"](args,key)
    for c in args.concurrency:
        subset=[r for r in rows if r["requested_concurrency"]==c]
        active={}
        all_clients={}
        admission={}
        fatal=False
        async with AsyncExitStack() as stack:
            async def open_one(i):
                nonlocal fatal
                try:
                    ws=await stack.enter_async_context(runner.open(key,diagnostics=True))
                    client=all_clients[i]=Client(runner,ws)
                    async with asyncio.timeout(args.timeout):
                        await client.ready_for_text()
                    active[i]=client
                except Exception as exc:
                    code=reason(exc)
                    # Acceptance stores classified Gateway admission errors safely.
                    if i in all_clients and all_clients[i].ev.server_error in P["ADMISSION_BLOCKERS"]:
                        code=all_clients[i].ev.server_error
                    admission[i]=code
                    fatal |= code not in P["ADMISSION_BLOCKERS"]
            try:
                await asyncio.gather(*(open_one(i) for i in range(1,c+1)))
                for n in range(args.repeats+args.warmup):
                    if n and fatal:
                        break
                    go=time.monotonic()+.05
                    tasks=[]
                    for row in subset[n*c:(n+1)*c]:
                        i=row["client"];row["admitted_concurrency"]=len(active)
                        if i not in active:
                            code=admission.get(i,"prior_turn_failed")
                            row.update(reason=code,outcome="rejected" if code in P["ADMISSION_BLOCKERS"] else "failed")
                        elif not fatal:
                            tasks.append(active[i].measure(row,go))
                        else:
                            row["reason"]="safety_stop"
                    await asyncio.gather(*tasks)
                    if any(r["outcome"]=="failed" for r in subset[n*c:(n+1)*c]):
                        fatal=True
            except BaseException:
                fatal=True
                raise
            finally:
                async def close_one(client):
                    if client.session_id is not None:
                        client.close_status="unconfirmed"
                        try:
                            await client.graceful_close(aborting=fatal)
                            client.close_status="confirmed"
                        except Exception:
                            pass
                await asyncio.gather(*(close_one(v) for v in all_clients.values()),return_exceptions=True)
                for row in subset:
                    if row["client"] in all_clients:
                        row["session_close_status"]=all_clients[row["client"]].close_status
                fatal |= any(v.close_status=="unconfirmed" for v in all_clients.values())
        if fatal:
            return "safety_stop"
    return "finished"


def token_description(values):
    return {k.removesuffix("_ms"):v for k,v in describe(values).items()}


def summary(rows):
    groups={}
    for row in rows:
        if not row["warmup"]:
            groups.setdefault((row["requested_concurrency"],row["admitted_concurrency"]),[]).append(row)
    return [{"profile":"api","route_identity":ROUTE,"requested_concurrency":c,"admitted_concurrency":a,"attempts":len(rs),
             "completed":sum(r["outcome"]=="completed" for r in rs),"outcomes":dict(Counter(r["outcome"] for r in rs)),
             "reasons":dict(Counter(r["reason"] for r in rs if r["reason"])),
             "metrics":{m:describe([r.get(m) for r in rs if r["outcome"]=="completed"]) for m in METRICS if m not in ("input_tokens","output_tokens")},
             "token_usage":{source:{m:token_description([r.get(m) for r in rs if r["outcome"]=="completed" and r.get("token_source")==source]) for m in ("input_tokens","output_tokens")} for source in ("response_usage","native_stage")}}
            for (c,a),rs in sorted(groups.items())]


def run(argv=None):
    argv=sys.argv[1:] if argv is None else argv
    try:
        config=None
        if not argv:
            from realtime_test_config import load_config,safe_parse,TestConfigError
            try:
                config=load_config("llm_performance");args=safe_parse(parse,config.argv)
            except TestConfigError as exc:
                print("benchmark blocked:",exc.code,file=sys.stderr);return 2
        else:
            args=parse(argv)
        P["validate_url"](args.url);A["validate_url"](args.url);budget=plan(args)
        if not args.run:
            print(json.dumps({"mode":"dry_run","plan":budget},indent=2));return 0
        key=(config.keys if config else os.environ).get(P["API_KEY"],"")
        require(P["KEY"].fullmatch(key),"test_keys_required")
        if config:
            args.report_dir.parent.mkdir(parents=True,exist_ok=True)
        rows=[{"profile":"api","route_identity":ROUTE,"requested_concurrency":c,"admitted_concurrency":0,
               "client":i,"round":n+1,"warmup":n<args.warmup,"outcome":"not_run","reason":"not_started",
               "metrics_status":"NOT_OBSERVED","session_close_status":"NOT_OBSERVED",
               "token_source":"NOT_OBSERVED",**dict.fromkeys(METRICS)}
              for c in args.concurrency for n in range(args.warmup+args.repeats) for i in range(1,c+1)]
        async def bounded():
            return await asyncio.wait_for(matrix(args,key,rows),args.max_run_seconds)
        try:
            stop=asyncio.run(bounded())
        except TimeoutError:
            stop="run_budget_exhausted"
        except KeyboardInterrupt:
            stop="interrupted"
        measured=[r for r in rows if not r["warmup"]]
        success=stop=="finished" and all(r["outcome"]=="completed" and r["session_close_status"]=="confirmed" for r in measured)
        status="complete" if success and all(r["metrics_status"]=="complete" for r in measured) else "partial" if success else "failed"
        result={"version":1,"mode":"live_test_gateway","status":status,"stop_reason":stop,"plan":budget,
                "rows":rows,"summary":summary(rows)}
        os.mkdir(args.report_dir,mode=0o700)
        for name in ("report.json","turns.csv"):
            fd=os.open(args.report_dir/name,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
            with os.fdopen(fd,"w",encoding="utf-8",newline="") as f:
                if name.endswith(".json"):
                    json.dump(result,f,ensure_ascii=False,allow_nan=False,indent=2)
                else:
                    cols=("profile","route_identity","requested_concurrency","admitted_concurrency","round","client","warmup",
                          "outcome","reason","metrics_status","session_close_status","output_cap_readback","token_source",*METRICS)
                    w=csv.DictWriter(f,fieldnames=cols,extrasaction="ignore");w.writeheader();w.writerows(rows)
        for g in result["summary"]:
            print(json.dumps(g,ensure_ascii=False,allow_nan=False))
        print(f"status={status}; stop_reason={stop}; report={args.report_dir.name}")
        return 0 if status=="complete" else 2 if success else 1
    except (Check,A["CheckError"]) as exc:
        print("benchmark blocked:",exc.code,file=sys.stderr);return 2
    except (OSError,ValueError,ImportError):
        print("benchmark blocked: local_configuration_or_report_failure",file=sys.stderr);return 2


if __name__=="__main__":
    sys.exit(run())
