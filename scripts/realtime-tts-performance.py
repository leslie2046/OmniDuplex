#!/usr/bin/env python3
"""Direct speech TTFA benchmark, no ASR/VAD/Judge/LLM. No arguments: .env.test."""
from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
from collections import Counter
import csv
import json
import os
from pathlib import Path
import runpy
import sys
import time
import uuid

# Share the existing bounded transport, target policy, redacted classification,
# percentile and request-local trace decoder, not its voice-input run path.
P = runpy.run_path(str(Path(__file__).with_name("realtime-performance.py")))
Check, require, obj, ident = (P[k] for k in ("Check", "require", "obj", "ident"))
elapsed, num, describe, classify = (P[k] for k in ("elapsed", "num", "describe", "classify"))
PARTS = ("您好。", "请在提示音后留言。")
CADENCE = .2
RATE = 24000
STAGES = {"api": {"5"}, "local": {"3", "4"}}
GATEWAY_FIELDS = ("submit_ms", "commit_ms", "accepted_to_first_audio_ms",
                  "accepted_to_last_audio_ms", "first_audio_ms", "last_audio_ms", "end_ms")
METRICS = ("client_first_append_to_pcm_ms", "client_commit_to_pcm_ms",
           "client_first_append_to_done_ms", "client_append_to_commit_ms",
           *(("gateway_" + k) for k in GATEWAY_FIELDS),
           "worker_first_text_ms", "worker_first_pcm_ms", "worker_text_to_pcm_ms")
SPEECH_ERRORS = {"speech_unavailable", "speech_busy", "speech_conflict", "speech_invalid",
                 "speech_limit", "speech_timeout", "speech_update_failed", "speech_incomplete"}
MAX_EVENTS = 8192

def trace_evidence(trace, rid, profile, samples):
    sid = ident(trace.get("session_id"))
    if not sid or trace.get("id") != P["ref"](sid, "response", rid):
        return None
    require(trace.get("origin") == "speech" and trace.get("status") == "completed"
            and all(trace.get(k) is None for k in ("input_ref", "ttft_ms", "ttfa_ms", "input_tokens", "output_tokens")),
            "unexpected_speech_trace")
    detail = obj(trace.get("trace_detail"))
    speech = obj(detail.get("speech"))
    require(speech.get("source") == "speech" and type(speech.get("audio_samples")) is int
            and speech["audio_samples"] == samples, "speech_trace_pcm_mismatch")
    stages, complete = P["stage_rows"](profile, trace)
    # Direct speech must not exercise Stage0/1/2. Check legacy snapshot too.
    require(set(obj(trace.get("stages"))) <= STAGES[profile]
            and all(r["stage_id"] in STAGES[profile] for r in stages), "unexpected_stage")
    result = {"gateway_" + k: num(speech.get(k)) for k in GATEWAY_FIELDS}
    result.update(stages=stages, config_cache="unknown", provider_ws="unknown")
    request_stages = [obj(obj(r).get("stages")).get("5") for r in detail.get("native_requests", [])
                      if isinstance(r, dict)] if isinstance(detail.get("native_requests"), list) else []
    if profile == "api" and complete and len([s for s in request_stages if isinstance(s, dict)]) == 1:
        result.update(P["tts_worker_evidence"](next(s for s in request_stages if isinstance(s, dict))))
    result["metrics_status"] = ("complete" if complete and {r["stage_id"] for r in stages} == STAGES[profile]
                                and all(r["observation"] == "complete" for r in stages)
                                and all(result[k] is not None for k in ("gateway_submit_ms", "gateway_accepted_to_first_audio_ms", "gateway_end_ms"))
                                else "partial")
    return result


class SpeechClient(P["Client"]):
    def __init__(self, *args):
        super().__init__(*args)
        self.finished = set()

    async def open(self):
        from websockets.asyncio.client import connect
        class FixedTarget(connect):
            def process_redirect(self, exc):
                return exc
        self.ws = await FixedTarget(P["protocol_url"](self.url),
                                    additional_headers={"Authorization": "Bearer " + self.key},
                                    proxy=None, open_timeout=self.args.timeout, close_timeout=1,
                                    max_size=P["MAX_FRAME"], max_queue=16)
        body = {"type":"realtime", "model":"cascade", "output_modalities":["audio"], "tools":[],
                "turn_detection":None, "audio":{"input":{"format":{"type":"audio/pcm","rate":16000}},
                                              "output":{"format":{"type":"audio/pcm","rate":RATE}}},
                "overlap_policy":"listen_only", "playback_commit_policy":"ack_only", "extra_body":{"auto_response":False}}
        await self.send("session.update", session=body)
        created = updated = None
        async with asyncio.timeout(self.args.timeout):
            for _ in range(128):
                _, e = await self.receive(self.admission_evidence)
                if e["type"] == "session.created":
                    created = obj(e.get("session"))
                elif e["type"] == "session.updated":
                    updated = obj(e.get("session"))
                else:
                    require(not e["type"].startswith(("response.", "input_audio_buffer.", "conversation.item.")),
                            "unexpected_speech_input")
                if created is not None and updated is not None:
                    break
        require(created is not None and updated is not None and ident(created.get("id"))
                and created["id"] == updated.get("id") and updated.get("type") == "realtime"
                and updated.get("model") == "cascade" and updated.get("output_modalities") == ["audio"]
                and obj(obj(updated.get("audio")).get("output")).get("format") == body["audio"]["output"]["format"]
                and updated.get("playback_commit_policy") == "ack_only"
                and not updated.get("tools"), "session_contract")
        mode = updated.get("omniduplex_speech")
        require(mode in ("buffered", "incremental") and
                (self.profile != "local" or mode == "buffered"), "speech_unavailable")
        self.session_report = {"speech_mode": mode, "route_identity": "operator_configured_not_verified"}
        self.admission_evidence["phase"] = "ready"

    async def receive(self, evidence, *, closing=False):
        # Preserve standard checks, adding only direct-speech error codes.
        raw = await self.ws.recv()
        tick = time.monotonic()
        e = P["decode"](raw)
        kind = e["type"]
        safe = kind if kind in P["SAFE_EVENTS"] or kind in (
            "speech_text_buffer.updated", "playback.acknowledged") else "other"
        counts = evidence.setdefault("received_event_counts", {})
        counts[safe] = counts.get(safe, 0) + 1
        if kind == "session.created" and not closing:
            self.session_id = ident(obj(e.get("session")).get("id"))
        if not closing:
            require(kind not in P["OLD_ALIASES"] | P["VOICE_DISALLOWED"], "unexpected_output_modality")
            require(kind not in ("session.closed", "session.expired"), "unexpected_session_end")
            require(not P["has_tool"](e), "unexpected_tool")
            if kind == "error":
                code = obj(e.get("error")).get("code")
                raise Check(code if isinstance(code, str) and code in SPEECH_ERRORS | P["SAFE_ERRORS"] else "server_error")
        return tick, e

    async def send(self, kind, **fields):
        # This benchmark never forwards a user message, response.create or tool.
        require(kind in {"session.update", "session.close", "speech_text_buffer.append",
                         "speech_text_buffer.commit", "speech_text_buffer.clear", "playback.ack"},
                "unexpected_speech_input")
        await self.ws.send(json.dumps({"type":kind, "event_id":uuid.uuid4().hex, **fields},
                                      ensure_ascii=False, allow_nan=False, separators=(",",":")))

    async def turn(self, unused, row, go):
        mode = self.session_report["speech_mode"]
        request = uuid.uuid4().hex
        stamps, evidence = {}, {}
        row["diagnostics"] = evidence
        sent, acked, committed_ack = 0, 0, False
        rid = ack_rid = item = None
        output_bytes = 0
        nonzero = False
        transcript = []
        trace_candidates = []
        terminal = receipt = False
        lag = 0.0

        async def feed():
            nonlocal sent, lag
            for i, part in enumerate(PARTS):
                target = go + i * CADENCE
                await asyncio.sleep(max(0, target-time.monotonic()))
                now = time.monotonic()
                lag = max(lag, (now-target)*1000)
                if i == 0:
                    stamps["append"] = now
                sent = i+1
                await self.send("speech_text_buffer.append", request_id=request, seq=i, text=part,
                                **({"busy":"reject"} if i == 0 else {}))
            target = go+len(PARTS)*CADENCE
            await asyncio.sleep(max(0, target-time.monotonic()))
            stamps["commit"] = time.monotonic()
            lag = max(lag, (stamps["commit"]-target)*1000)
            await self.send("speech_text_buffer.commit", request_id=request, seq=len(PARTS))

        async def read():
            nonlocal acked, committed_ack, rid, ack_rid, item, output_bytes, nonzero, terminal, receipt
            for _ in range(MAX_EVENTS):
                tick, e = await self.receive(evidence)
                kind = e["type"]
                require(not kind.startswith(("input_audio_buffer.", "conversation.item.input_"))
                        and obj(e.get("item")).get("role") != "user", "unexpected_speech_input")
                if kind == "speech_text_buffer.updated":
                    seq = e.get("next_seq")
                    require(e.get("request_id") == request and type(seq) is int and acked <= seq <= sent
                            and e.get("state") in ("buffering", "synthesizing")
                            and type(e.get("committed")) is bool and not (committed_ack and not e["committed"]),
                            "foreign_speech_request")
                    acked = seq
                    if e["committed"]:
                        require("commit" in stamps and seq == len(PARTS), "speech_commit_mismatch")
                        committed_ack = True
                    if "response_id" in e:
                        value = ident(e["response_id"])
                        require(value and ack_rid in (None,value) and rid in (None,value), "foreign_response")
                        ack_rid = value
                    continue
                if kind == "console.performance.response":
                    # Hold at most eight short-lived raw trace snapshots, never
                    # include their ids or unchecked contents in the report.
                    require(len(trace_candidates) < 8, "unexpected_speech_trace")
                    trace_candidates.append(obj(e.get("trace")))
                    continue
                if kind == "playback.acknowledged":
                    d = obj(e.get("event"))
                    expected = output_bytes*500//RATE
                    require(terminal and not receipt and d.get("item_id") == item
                            and d.get("session_id") == self.session_id
                            and type(d.get("committed_ms")) is int and d["committed_ms"] == expected
                            and type(d.get("played_ms")) is int and d["played_ms"] == expected,
                            "playback_receipt_mismatch")
                    receipt = True
                    break
                if kind == "response.created":
                    r = obj(e.get("response"))
                    meta = obj(r.get("metadata"))
                    found = P["response_id"](e)
                    require(rid is None and found and found not in self.finished and ack_rid in (None,found)
                            and meta.get("source") == "speech" and meta.get("request_id") == request
                            and r.get("status") == "in_progress" and r.get("output_modalities") == ["audio"]
                            and "append" in stamps and (mode == "incremental" or "commit" in stamps),
                            "foreign_speech_response")
                    rid = found
                    stamps["created"] = tick
                    continue
                if kind.startswith("response."):
                    require(rid and P["response_id"](e) == rid and not terminal, "foreign_response")
                    if kind in ("response.output_audio.delta", "response.output_audio_transcript.delta"):
                        iid = ident(e.get("item_id"))
                        require(iid == "item_"+rid and item in (None,iid), "foreign_output_item")
                        item = iid
                    if kind == "response.output_audio.delta":
                        require(e.get("format","pcm16") == "pcm16" and e.get("sample_rate_hz",RATE) == RATE
                                and isinstance(e.get("delta"), str), "invalid_audio")
                        try:
                            pcm = base64.b64decode(e["delta"], validate=True)
                        except (ValueError,binascii.Error):
                            raise Check("invalid_audio") from None
                        require(pcm and len(pcm)%2 == 0, "invalid_audio")
                        output_bytes += len(pcm)
                        require(output_bytes <= self.args.max_output_seconds*RATE*2, "output_limit")
                        nonzero |= any(pcm)
                        stamps.setdefault("pcm",tick)
                    elif kind == "response.output_audio_transcript.delta":
                        text = e.get("delta")
                        require(isinstance(text,str) and len(text)>0, "invalid_transcript")
                        transcript.append(text)
                        require(sum(map(len,transcript)) <= 4096, "output_limit")
                    elif kind == "response.done":
                        r = obj(e.get("response"))
                        meta = obj(r.get("metadata"))
                        require(meta.get("source") == "speech" and meta.get("request_id") == request
                                and r.get("status") == "completed" and "commit" in stamps and committed_ack
                                and nonzero and "".join(transcript) == "".join(PARTS)
                                and output_bytes*500//RATE > 0, "incomplete_speech_response")
                        terminal = True
                        self.finished.add(rid)
                        stamps["done"] = tick
                        # Cumulative synthetic sink. No real loudspeaker or
                        # per-chunk ACK backlog. Await matching final receipt.
                        cursor = output_bytes*500//RATE
                        await self.send("playback.ack", response_id=rid, item_id=item,
                                        committed_ms=cursor, played_ms=cursor)
                    else:
                        require(kind in {"response.output_audio.done","response.output_audio_transcript.done",
                                         "response.output_item.added","response.output_item.done",
                                         "response.content_part.added","response.content_part.done","response.speak"},
                                "unexpected_speech_response")
                elif kind.startswith("conversation.item."):
                    require(rid and not terminal and obj(e.get("item")).get("role") == "assistant"
                            and obj(e.get("item")).get("id") == "item_"+rid, "foreign_output_item")
                else:
                    require(kind not in ("session.created","session.updated","session.resumed","output_audio_buffer.cleared"),
                            "unexpected_speech_response")
            require(receipt, "playback_receipt_missing")
            # Collect only bounded post-terminal diagnostics, reject late
            # output, including if the terminal receipt was the first event.
            until = time.monotonic()+self.args.trace_grace
            try:
                async with asyncio.timeout_at(until):
                    for _ in range(128):
                        _, e = await self.receive(evidence)
                        if e["type"] == "console.performance.response":
                            require(len(trace_candidates)<8,"unexpected_speech_trace")
                            trace_candidates.append(obj(e.get("trace")))
                        else:
                            require(not e["type"].startswith(("response.","conversation.item.","input_audio_buffer.","speech_text_buffer."))
                                    and e["type"] != "playback.acknowledged", "late_response_event")
            except TimeoutError:
                pass
            matches = [m for t in trace_candidates if (m:=trace_evidence(t,rid,self.profile,output_bytes//2)) is not None]
            require(len(matches)<=1,"unexpected_speech_trace")
            if matches:
                row.update(matches[0])

        tasks = [asyncio.create_task(feed()), asyncio.create_task(read())]
        try:
            async with asyncio.timeout(self.args.timeout+self.args.trace_grace+1):
                await asyncio.gather(*tasks)
            require(receipt and terminal, "incomplete_speech_response")
            row.update(outcome="completed", reason=None)
        except Exception as exc:
            reason = classify(exc)
            row.update(outcome="failed", reason=reason)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if sent and not terminal and self.ws.close_code is None:
                try:
                    async with asyncio.timeout(1):
                        await self.send("speech_text_buffer.clear", request_id=request)
                except Exception:
                    pass
            row.update(client_first_append_to_pcm_ms=elapsed(stamps.get("append"),stamps.get("pcm")),
                       client_commit_to_pcm_ms=elapsed(stamps.get("commit"),stamps.get("pcm")),
                       client_append_to_commit_ms=elapsed(stamps.get("append"),stamps.get("commit")),
                       client_first_append_to_done_ms=elapsed(stamps.get("append"),stamps.get("done")),
                       pcm_before_commit=(stamps["pcm"]<stamps["commit"]) if "pcm" in stamps and "commit" in stamps else None,
                       output_pcm_bytes=output_bytes, playback_receipt_confirmed=receipt,
                       max_send_lag_ms=round(lag,3), first_send_offset_ms=elapsed(go, stamps.get("append")))
            evidence.update(parts_sent=sent, parts_acknowledged=acked, commit_acknowledged=committed_ack)


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url",required=True)
    parser.add_argument("--profile",choices=("local","api","both"),default="both")
    parser.add_argument("--concurrency",default="1,2,5")
    for name,default in (("repeats",1),("warmup",0),("max-turns",64),("max-run-seconds",180),
                         ("max-output-seconds",15),("timeout",30)):
        parser.add_argument("--"+name,type=int,default=default)
    parser.add_argument("--trace-grace",type=float,default=2)
    parser.add_argument("--ready-wait-ms",type=int,default=0)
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
            and 1<=args.max_output_seconds<=120 and 5<=args.timeout<=120 and .1<=args.trace_grace<=10
            and 0<=args.ready_wait_ms<=2000):
        parser.error("invalid benchmark bounds")
    if args.run and (not args.confirm_test_target or not args.report_dir or args.report_dir.exists()):
        parser.error("real run requires explicit confirmation and new report directory")
    return args


def plan(args):
    profiles=P["selected_profiles"](args)
    connections=sum(args.concurrency)*len(profiles)
    turns=connections*(args.repeats+args.warmup)
    require(connections<=64 and turns<=args.max_turns,"turn_budget_exceeded")
    return {"profiles":list(profiles),"concurrency":args.concurrency,"repeats":args.repeats,"warmup":args.warmup,
            "planned_connections":connections,"planned_turns":turns,"fixed_text_chars_per_turn":sum(map(len,PARTS)),
            "parts":len(PARTS),"cadence_ms":int(CADENCE*1000),"output_rate":RATE,"ready_wait_ms":args.ready_wait_ms,
            "max_received_audio_seconds_per_turn":args.max_output_seconds,"max_run_seconds":args.max_run_seconds,
            "cost_boundary":"bounded stimulus count only; actual billing may differ; no retry",
            "workload":"direct_speech_synchronized_closed_loop","route_identity":"operator_configured_not_verified"}


async def matrix(args,keys,rows):
    for c in args.concurrency:
        for profile in P["selected_profiles"](args):
            clients=[SpeechClient(args.url,keys[profile],profile,args) for _ in range(c)]
            active={}
            fatal=False
            async def open_one(i,client):
                nonlocal fatal
                try:
                    await client.open()
                    active[i]=client
                except Exception as exc:
                    reason=classify(exc)
                    if reason not in P["ADMISSION_BLOCKERS"]:
                        fatal=True
                    return reason
                return None
            subset=[r for r in rows if r["requested_concurrency"]==c and r["profile"]==profile]
            try:
                admission=await asyncio.gather(*(open_one(i,client) for i,client in enumerate(clients)))
                if active and not fatal and args.ready_wait_ms:
                    await asyncio.sleep(args.ready_wait_ms/1000)
                for n in range(args.warmup+args.repeats):
                    go=time.monotonic()+.05
                    tasks=[]
                    for row in subset[n*c:(n+1)*c]:
                        i=row["client"]-1
                        row["admitted_concurrency"]=len(active)
                        if i not in active:
                            row.update(outcome="rejected" if admission[i] in P["ADMISSION_BLOCKERS"] else "failed",
                                       reason=admission[i] or "prior_turn_failed")
                        elif not fatal:
                            row.update(active[i].session_report)
                            tasks.append((i,row,asyncio.create_task(active[i].turn(None,row,go))))
                        else:
                            row["reason"]="safety_stop"
                    await asyncio.gather(*(t for _,_,t in tasks))
                    for i,row,_ in tasks:
                        if row["outcome"]!="completed":
                            fatal=True
                            await active.pop(i).close()
                    if fatal:
                        break
            finally:
                await asyncio.gather(*(client.close() for client in clients),return_exceptions=True)
                for row in subset:
                    row["session_close_status"]=clients[row["client"]-1].close_status
                fatal |= any(client.close_status=="unconfirmed" for client in clients)
            if fatal:
                return "safety_stop"
    return "finished"


def summary(rows, *, by_connection=False):
    groups={}
    for r in rows:
        if not r["warmup"]:
            key=(r["profile"],r["requested_concurrency"],r.get("admitted_concurrency",0),
                 r.get("speech_mode","unknown"),r.get("config_cache","unknown") if by_connection else "all",
                 r.get("provider_ws","unknown") if by_connection else "all")
            groups.setdefault(key,[]).append(r)
    return [{"profile":k[0],"requested_concurrency":k[1],"admitted_concurrency":k[2],
             "speech_mode":k[3],"config_cache":k[4],"provider_ws":k[5],"attempts":len(rs),
             "completed":sum(r["outcome"]=="completed" for r in rs),
             "pcm_before_commit_count":sum(r.get("pcm_before_commit") is True and r["outcome"]=="completed" for r in rs),
             "outcomes":dict(Counter(r["outcome"] for r in rs)),
             "reasons":dict(Counter(r["reason"] for r in rs if r.get("reason"))),
             "stages":[{"stage_id":sid,
                        **{m:describe([s.get(m) for r in rs if r["outcome"]=="completed"
                                       for s in r.get("stages",[]) if s["stage_id"]==sid])
                           for m in ("first_output_ms","total_ms")}}
                       for sid in sorted(STAGES[k[0]])],
             **{m:describe([r.get(m) for r in rs if r["outcome"]=="completed"]) for m in METRICS}}
            for k,rs in sorted(groups.items())]


def run(argv=None):
    argv=sys.argv[1:] if argv is None else argv
    config=None
    try:
        if not argv:
            from realtime_test_config import load_config,safe_parse,TestConfigError
            try:
                config=load_config("tts_performance")
                args=safe_parse(parse,config.argv)
            except TestConfigError as exc:
                print("benchmark blocked:",exc.code,file=sys.stderr)
                return 2
        else:
            args=parse(argv)
        P["validate_url"](args.url)
        budget=plan(args)
        if not args.run:
            print(json.dumps({"mode":"dry_run","plan":budget},indent=2))
            return 0
        source=config.keys if config else os.environ
        keys={p:source.get(P["API_KEY"] if p=="api" else P["LOCAL_KEY"],"") for p in budget["profiles"]}
        require(all(P["KEY"].fullmatch(k) for k in keys.values()) and len(set(keys.values()))==len(keys),
                "test_keys_required")
        if config:
            args.report_dir.parent.mkdir(parents=True,exist_ok=True)
        rows=[{"profile":p,"requested_concurrency":c,"admitted_concurrency":0,"client":i+1,"round":n+1,
               "warmup":n<args.warmup,"outcome":"not_run","reason":"not_started","metrics_status":"NOT_OBSERVED"}
              for c in args.concurrency for p in budget["profiles"] for n in range(args.repeats+args.warmup) for i in range(c)]
        async def bounded():
            return await asyncio.wait_for(matrix(args,keys,rows),args.max_run_seconds)
        try:
            stop=asyncio.run(bounded())
        except TimeoutError:
            stop="run_budget_exhausted"
        except KeyboardInterrupt:
            stop="interrupted"
        results=summary(rows)
        measured=[r for r in rows if not r["warmup"]]
        success=stop=="finished" and all(r["outcome"]=="completed" for r in measured)
        complete=success and all(r["metrics_status"]=="complete" and r.get("max_send_lag_ms",101)<=100 for r in measured)
        status="complete" if complete else "partial" if success else "failed"
        report={"version":1,"mode":"live_test_gateway","status":status,"stop_reason":stop,"plan":budget,
                "rows":rows,"summary":results,"connection_state_summary":summary(rows,by_connection=True)}
        os.mkdir(args.report_dir,mode=0o700)
        for name in ("report.json","turns.csv","stages.csv"):
            fd=os.open(args.report_dir/name,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
            with os.fdopen(fd,"w",encoding="utf-8",newline="") as f:
                if name.endswith(".json"):
                    json.dump(report,f,ensure_ascii=False,allow_nan=False,indent=2)
                elif name=="stages.csv":
                    common=("profile","requested_concurrency","admitted_concurrency","round","client","warmup")
                    fields=(*common,"request","stage_id","stage","start_basis","first_basis","first_output_ms","total_ms","observation")
                    w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore");w.writeheader()
                    for row in rows:
                        w.writerows({**{k:row[k] for k in common},**value} for value in row.get("stages",[]))
                else:
                    columns=("profile","requested_concurrency","admitted_concurrency","round","client","warmup",
                             "outcome","reason","speech_mode","metrics_status","config_cache","provider_ws",
                             "pcm_before_commit","max_send_lag_ms","playback_receipt_confirmed",*METRICS)
                    w=csv.DictWriter(f,fieldnames=columns,extrasaction="ignore");w.writeheader();w.writerows(rows)
        for g in results:
            d=g["client_first_append_to_pcm_ms"]
            print(f"{g['profile']} C={g['requested_concurrency']} {g['speech_mode']} "
                  f"{g['config_cache']}/{g['provider_ws']} {g['completed']}/{g['attempts']} "
                  f"Speech-TTFA n={d['n']} P50={d['p50_ms']}ms P95={d['p95_ms']}ms")
            for metric in ("gateway_accepted_to_first_audio_ms","gateway_first_audio_ms","worker_first_text_ms",
                           "worker_first_pcm_ms","worker_text_to_pcm_ms","client_commit_to_pcm_ms"):
                x=g[metric]
                print(f"  {metric}: n={x['n']} P50={x['p50_ms']}ms P95={x['p95_ms']}ms")
            for stage in g["stages"]:
                print(f"  Stage {stage['stage_id']} first {stage['first_output_ms']} total {stage['total_ms']}")
        print(f"status={status}; stop_reason={stop}; report={args.report_dir.name}")
        return 0 if complete else 2 if success else 1
    except Check as exc:
        print("benchmark blocked:",exc.code,file=sys.stderr)
        return 2
    except (OSError,ValueError,ImportError):
        print("benchmark blocked: local_configuration_or_report_failure",file=sys.stderr)
        return 2


if __name__=="__main__":
    sys.exit(run())
