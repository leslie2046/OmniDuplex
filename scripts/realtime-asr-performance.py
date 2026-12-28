#!/usr/bin/env python3
"""ASR final latency on the supported Realtime voice path, not an ASR-only service.

No args: .env.test. --from-report selects offline extraction from an existing
full-path report. Live runs can generate replies and incur downstream charges.
"""
from __future__ import annotations

import asyncio
import csv
import json
import os
from pathlib import Path
import runpy
import sys

P = runpy.run_path(str(Path(__file__).with_name("realtime-performance.py")))
require, Check, obj, num, describe = (P[k] for k in ("require","Check","obj","num","describe"))
METRICS = ("client_speech_end_to_asr_final_ms", "client_endpoint_to_asr_final_ms",
           "client_commit_to_asr_final_ms", "client_speech_end_to_endpoint_ms",
           "client_endpoint_to_commit_ms", "client_first_send_to_first_partial_ms",
           "client_speech_started_to_first_partial_ms", "client_first_partial_to_asr_final_ms",
           "stage0_first_output_ms", "stage0_total_ms")
MODES = ("streaming","batch","unknown")
OUTCOMES = ("completed","failed","rejected","not_run")
# Existing runner emits bounded reason codes, not provider-controlled strings.
SAFE_REASONS = frozenset(P["SAFE_ERRORS"]) | frozenset(P["FATAL"]) | frozenset(P["ADMISSION_BLOCKERS"]) | {
    "success","completed","timeout","not_started","in_progress","run_budget_exhausted","interrupted",
    "transport_or_protocol_failure","connection_closed","auth_rejected","handshake_failed","prior_turn_failed",
    "unsafe_rate_limit","safety_stop","no_response","partial"}


def project_row(row):
    """Report only bounded numeric/enum evidence already matched by the voice runner."""
    a = obj(row.get("performance_analysis"))
    spans = obj(a.get("milestones_ms"))
    matching = a.get("input_association") == "matched_final_asr" and num(
        obj(a.get("client_offsets_ms")).get("asr_final")) is not None
    mode = a.get("asr_mode") if matching and a.get("asr_mode") in MODES else "unknown"
    pacing = row.get("pacing_status")
    pacing = pacing if pacing in ("ok","degraded","NOT_OBSERVED") else "unknown"
    result = {"profile":row.get("profile"),"requested_concurrency":row.get("requested_concurrency"),
              "admitted_concurrency":row.get("admitted_concurrency"),
              "client":row.get("client"),"round":row.get("round"),"warmup":row.get("warmup"),
              "asr_mode":mode,"final_observed":matching,
              "downstream_outcome":row.get("outcome") if row.get("outcome") in OUTCOMES else "unknown",
              "reason":None if row.get("outcome")=="completed" else (row.get("reason") if isinstance(row.get("reason"),str) and row["reason"] in SAFE_REASONS else "other"),
              "pacing_status":pacing,
              "session_close_status":row.get("session_close_status") if row.get("session_close_status") in
                  ("confirmed","unconfirmed","NOT_OBSERVED") else "unknown",
              **{m:num(spans.get(m)) if matching else None for m in METRICS}}
    result.update(stage0_first_output_ms=None,stage0_total_ms=None,stage0_observation="NOT_OBSERVED",
                  stage0_observed_requests=0)
    stages=row.get("stages",[])
    if matching and a.get("trace_association")=="matched_response_and_input" and isinstance(stages,list):
        stage0=[s for s in stages if isinstance(s,dict) and s.get("stage_id")=="0"
                and s.get("observation") in ("complete","partial")
                and (row.get("profile")=="local" or s.get("api_asr_completed") is True)]
        result["stage0_observed_requests"]=len(stage0)
        # Multiple native requests cannot be silently added or conflated.
        if len(stage0)==1:
            result["stage0_first_output_ms"]=num(stage0[0].get("first_output_ms"))
            result["stage0_total_ms"]=num(stage0[0].get("total_ms"))
            result["stage0_observation"]=stage0[0]["observation"]
    result["final_latency_valid"]=bool(matching and pacing=="ok" and
        result[METRICS[0]] is not None)
    return result


def project(rows):
    require(isinstance(rows,list) and 0<len(rows)<=1000,"invalid_report_rows")
    result=[]
    for r in rows:
        if not isinstance(r,dict) or r.get("profile") not in ("api","local") or type(r.get("warmup")) is not bool:
            continue
        c=r.get("requested_concurrency");admitted=r.get("admitted_concurrency")
        if (type(c) is not int or not 1<=c<=16 or type(admitted) is not int or not 0<=admitted<=c
                or type(r.get("client")) is not int or not 1<=r["client"]<=c
                or type(r.get("round")) is not int or not 1<=r["round"]<=55):
            continue
        result.append(project_row(r))
    require(bool(result),"invalid_report_rows")
    return result


def summarize(rows):
    from collections import Counter
    groups={}
    for row in rows:
        if not row["warmup"]:
            groups.setdefault((row["profile"],row["requested_concurrency"],row["admitted_concurrency"],row["asr_mode"]),[]).append(row)
    output=[]
    for (profile,c,admitted,mode),members in sorted(groups.items()):
        ok=[r for r in members if r["final_latency_valid"]]
        output.append({"profile":profile,"requested_concurrency":c,"admitted_concurrency":admitted,
                       "asr_mode":mode,"attempts":len(members),"matched_final":sum(r["final_observed"] for r in members),
                       "valid_final_latency":len(ok),"downstream_outcomes":dict(Counter(r["downstream_outcome"] for r in members)),
                       "reasons":dict(Counter(r["reason"] for r in members if r["reason"] is not None)),
                       "metrics":{m:describe([r[m] for r in ok]) for m in METRICS}})
    return output


def existing_report(path):
    try:
        with Path(path).open("rb") as f:
            raw=f.read(64*1024*1024+1)
        require(len(raw)<=64*1024*1024,"report_too_large")
        data=json.loads(raw)
    except (OSError,ValueError,RecursionError):
        raise Check("invalid_report") from None
    rows=project(obj(data).get("rows"))
    return {"mode":"existing_full_pipeline_report","isolation":"not_isolated_previous_voice_benchmark",
            "summary":summarize(rows)}


def parse(argv):
    # Deliberately selects the configured API ASR application. Its actual mode
    # is measured only from public partials or matched Stage0 observations.
    require(not any(a=="--profile" or a.startswith("--profile=") for a in argv),
            "asr_runner_uses_api_profile")
    return P["parse"]([*argv,"--profile=api"])


def plan(args,fixture):
    result=P["plan"](args,fixture)
    result.update(workload="gateway_voice_path_observe_asr_final",isolation="not_asr_only",
                  downstream_generation="may_run_judge_llm_tts",asr_mode="operator_configured_until_observed")
    return result


def write(report,directory):
    directory.mkdir(mode=0o700)
    for name in ("report.json","turns.csv"):
        fd=os.open(directory/name,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        with os.fdopen(fd,"w",encoding="utf-8",newline="") as f:
            if name.endswith(".json"):
                json.dump(report,f,ensure_ascii=False,allow_nan=False,indent=2)
            else:
                fields=list(report["rows"][0])
                writer=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore")
                writer.writeheader();writer.writerows(report["rows"])


def run(argv=None):
    argv=sys.argv[1:] if argv is None else argv
    from realtime_test_config import load_config,safe_parse,TestConfigError
    try:
        if len(argv)==2 and argv[0]=="--from-report":
            print(json.dumps(existing_report(argv[1]),ensure_ascii=False,indent=2));return 0
        if "--from-report" in argv:
            raise Check("offline_report_requires_single_path")
        cfg=load_config("asr_performance") if not argv else None
        args=safe_parse(parse,cfg.argv) if cfg else parse(argv)
        P["validate_url"](args.url)
        fixture=P["load_audio"](args.wav,args.speech_end_sample,args.tail_ms)
        budget=plan(args,fixture)
        if not args.run:
            print(json.dumps({"mode":"dry_run","plan":budget},indent=2));return 0
        require(args.url!="wss://YOUR_TEST_GATEWAY/v1/realtime","invalid_target")
        key=(cfg.keys if cfg else os.environ).get(P["API_KEY"],"")
        require(P["KEY"].fullmatch(key),"test_keys_required")
        args.report_dir.parent.mkdir(parents=True,exist_ok=True)
        rows=P["make_rows"](args)
        async def bounded():
            return await asyncio.wait_for(P["run_matrix"](args,fixture,{"api":key},rows),args.max_run_seconds)
        try:
            stop=asyncio.run(bounded())
        except TimeoutError: stop="run_budget_exhausted"
        except KeyboardInterrupt: stop="interrupted"
        projected=project(rows)
        measured=[r for r in projected if not r["warmup"]]
        # A failed downstream turn may already contain a valid final ASR
        # sample; report it separately but never claim the whole run passed.
        status=("complete" if stop=="finished" and all(r["final_latency_valid"] and
                 r["asr_mode"]=="streaming" and r["downstream_outcome"]=="completed" and
                 r["session_close_status"]=="confirmed" for r in measured)
                else "partial" if any(r["final_latency_valid"] for r in measured) else "failed")
        report={"version":1,"mode":"live_gateway_voice_path","status":status,"stop_reason":stop,
                "plan":budget,"rows":projected,"summary":summarize(projected)}
        write(report,args.report_dir)
        for group in report["summary"]:
            print(json.dumps(group,ensure_ascii=False))
        print(f"status={status}; stop_reason={stop}; report={args.report_dir.name}")
        return 0 if status=="complete" else 1
    except (Check,TestConfigError) as exc:
        print("benchmark blocked:",exc.code,file=sys.stderr);return 2


if __name__=="__main__":
    raise SystemExit(run())
