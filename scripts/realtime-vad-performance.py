#!/usr/bin/env python3
"""Isolated native VAD replay (no Gateway/provider requests), or existing report projection."""
from __future__ import annotations

import argparse
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import json
import math
import os
import re
from pathlib import Path
import subprocess
import sys
import time
import uuid
import wave

RATE = 16000
FRAME = 320
PRESETS = {"fast": (300, 900), "balanced": (500, 1500), "patient": (1000, 3000)}
MARKER = "OD_VAD_REPORT "
METRICS = ("speech_end_to_candidate_audio_ms", "speech_end_to_endpoint_audio_ms",
           "speech_end_to_endpoint_wall_ms", "candidate_silence_elapsed_audio_ms", "candidate_to_endpoint_audio_ms", "smart_turn_queue_ms", "smart_turn_compute_ms",
           "smart_turn_result_to_resume_ms", "smart_turn_features_ms", "smart_turn_inference_ms",
           "endpoint_append_ms", "feed_max_lag_ms", "client_speech_end_to_endpoint_ms",
           "client_endpoint_to_commit_ms")

def elapsed(start, end):
    return round((end-start)*1000, 3) if start is not None and end is not None else None


def stats(values):
    v = sorted(x for x in values if type(x) in (int, float) and math.isfinite(x) and x >= 0)
    return {"n":len(v), "p50_ms":v[math.ceil(len(v)*.5)-1] if v else None,
            "p95_ms":v[math.ceil(len(v)*.95)-1] if v else None}


def summarize(rows):
    groups = {}
    for r in rows:
        if not r.get("warmup"):
            groups.setdefault((r["preset"],r["case"],r["concurrency"]), []).append(r)
    return [{"preset":p,"case":k,"concurrency":c,"attempts":len(rs),
             "passed":sum(r.get("outcome")=="passed" for r in rs),
             "metrics":{m:stats(r.get(m) for r in rs if r.get("outcome")=="passed") for m in METRICS}}
            for (p,k,c),rs in sorted(groups.items())]


def bounded_wav(path, annotation, tail_ms):
    with wave.open(str(path),"rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1,2,RATE,"NONE"):
            raise ValueError("invalid_wav_format")
        n = wav.getnframes()
        if not 0 < annotation <= n <= RATE*30 or annotation > RATE*15:
            raise ValueError("invalid_annotation")
        pcm = wav.readframes(n)
    if len(pcm)!=n*2 or not any(pcm[:2*annotation]) or any(pcm[2*annotation:]):
        raise ValueError("invalid_wav_or_nonzero_tail")
    return pcm[:annotation*2]+bytes(tail_ms*32)


def fixtures(pcm, end, tail_ms, pause_sample, pause_ms):
    items = [("natural",pcm,end,None)]
    if pause_sample is not None:
        pos=pause_sample*2; gap=bytes(pause_ms*32)
        items.append(("annotated_mid_pause",pcm[:pos]+gap+pcm[pos:],end+pause_ms*16,pause_sample))
    # A real all-silent stimulus (not treated as recognized speech). No synthetic
    # speech or fake semantic label. Quiet noise is deterministic and explicitly
    # labelled synthetic, not a representative background-noise corpus.
    items.append(("silence",bytes(RATE*2*3),None,None))
    import random, struct
    rng=random.Random(2841)
    items.append(("low_noise",b"".join(struct.pack("<h",rng.randint(-100,100)) for _ in range(RATE*3)),None,None))
    return items


async def replay(native, items, plan, providers):
    """Use the actual Native batching/ordered segment state machine with a
    private four-thread executor. Instrument only this replay's offload.
    """
    Batcher, Detector, Config, TurnScoreRequest = native
    silero, smart = providers
    clock=time.perf_counter
    class Instrumented(Batcher):
        def __init__(self, executor):
            super().__init__(executor)
            self.pending_observation={}
        def _offload(self, append, work, *args):
            request=append.request
            if not isinstance(request, TurnScoreRequest) or request.is_loading:
                return super()._offload(append,work,*args)
            detector=append.detector
            queued=clock()
            candidate_audio_ms=detector.vad.processed_ms
            pause_start=getattr(detector,"_pause_start_ms",None)
            e={"candidate_audio_ms":candidate_audio_ms,"silence_start_audio_ms":pause_start,
               "candidate_silence_elapsed_audio_ms":candidate_audio_ms-pause_start if pause_start is not None else None,
               "queue_ms":None,"compute_ms":None,"result_to_resume_ms":None,
               "features_ms":None,"inference_ms":None,"probability":None}
            detector.observations.append(e)
            self.pending_observation[id(append)]=e
            def tracked(*values):
                start=clock()
                e["queue_ms"]=elapsed(queued,start)
                try:
                    # Same production backend's predict = score(features).
                    # Separate actual operations, not an estimated split.
                    backend=smart.get()
                    features_start=clock()
                    f=backend.features(values[0])
                    mid=clock()
                    e["features_ms"]=elapsed(features_start,mid)
                    score=float(backend.score(f))
                    e["inference_ms"]=elapsed(mid,clock())
                    e["probability"]=score if math.isfinite(score) else None
                    return score
                finally:
                    e["compute_ms"]=elapsed(start,clock())
                    e["_finished"]=clock()
            return super()._offload(append,tracked,*args)
        def _step(self, append, finished):
            e=self.pending_observation.get(id(append))
            if e is not None and "_finished" in e:
                e["result_to_resume_ms"]=elapsed(e.pop("_finished"),clock())
                self.pending_observation.pop(id(append),None)
            return super()._step(append,finished)

    async def once(batcher, data, end, pause, preset, case, c, client, round_no, warmup, go):
        candidate, maximum=PRESETS[preset]
        config=Config.from_realtime({"type":"semantic_vad","eagerness":"auto",
            "candidate_silence_ms":candidate,"max_silence_ms":maximum,"completion_threshold":.5,
            "create_response":False,"interrupt_response":True})
        detector=Detector(config,backend_provider=silero,smart_turn_provider=smart)
        if (detector.candidate_silence_ms,detector.max_silence_ms,getattr(detector,"_completion_threshold",None)) != (candidate,maximum,.5):
            raise ValueError("native_vad_config_not_applied")
        detector.observations=[]
        result={"preset":preset,"case":case,"concurrency":c,"client":client,"round":round_no,
                "warmup":warmup,"mid_pause_sample":pause,"effective_vad":{"candidate_silence_ms":candidate,"max_silence_ms":maximum,
                "completion_threshold":.5},"speech_end_sample":end,
                "speech_started_count":0,"endpoints":[],"candidates":[],
                **dict.fromkeys(METRICS)}
        last_audio=None; lag=0
        frames=len(data)//2
        boundaries=sorted(set([0,frames]+([end] if end else [])))
        for a,b in zip(boundaries,boundaries[1:]):
            for pos in range(a,b,FRAME):
                stop=min(pos+FRAME,b)
                scheduled=go+stop/RATE
                await asyncio.sleep(max(0,scheduled-clock()))
                sent=clock()
                lag=max(lag,(sent-scheduled)*1000)
                if stop==end:last_audio=sent
                segments=await batcher.process_segments(detector,data[pos*2:stop*2],fmt="pcm16",sample_rate_hz=RATE)
                finished=clock()
                for seg in segments:
                    r=seg.result
                    if r.speech_started:
                        result["speech_started_count"]+=1
                    if r.should_commit:
                        result["endpoints"].append({"audio_ms":r.audio_end_ms,"reason":r.commit_reason,
                            "decision":r.semantic_decision,"probability":r.turn_complete_probability,
                            "append_ms":elapsed(sent,finished),
                            "wall_after_speech_end_ms":elapsed(last_audio,finished)})
        result["feed_max_lag_ms"]=round(lag,3)
        result["candidates"]=[{k:v for k,v in e.items() if not k.startswith("_")} for e in detector.observations]
        ep=result["endpoints"]
        negative=end is None
        result["outcome"]="passed" if (not ep and result["speech_started_count"]==0 if negative else
            len(ep)==1 and result["speech_started_count"]==1 and ep[0]["audio_ms"] is not None and
            ep[0]["audio_ms"]>=end/16) else "failed"
        if not negative and len(ep)==1:
            result["speech_end_to_endpoint_audio_ms"]=round(ep[0]["audio_ms"]-end/16,3)
            result["speech_end_to_endpoint_wall_ms"]=ep[0]["wall_after_speech_end_ms"]
            result["endpoint_append_ms"]=ep[0]["append_ms"]
            after=[e for e in result["candidates"] if e["candidate_audio_ms"]>=end/16]
            if after:
                e=after[0]
                result["speech_end_to_candidate_audio_ms"]=round(e["candidate_audio_ms"]-end/16,3)
                result["candidate_silence_elapsed_audio_ms"]=e["candidate_silence_elapsed_audio_ms"]
                result["candidate_to_endpoint_audio_ms"]=round(ep[0]["audio_ms"]-e["candidate_audio_ms"],3)
                for a,b in (("smart_turn_queue_ms","queue_ms"),("smart_turn_compute_ms","compute_ms"),
                            ("smart_turn_result_to_resume_ms","result_to_resume_ms"),
                            ("smart_turn_features_ms","features_ms"),("smart_turn_inference_ms","inference_ms")):
                    result[a]=e[b]
        if any(e["probability"] is None for e in result["candidates"]):
            result["outcome"]="failed"
        if pause is not None:
            result["pause_candidate_observed"]=any(
                pause/16 <= e["candidate_audio_ms"] <= pause/16+plan["pause_ms"]
                for e in result["candidates"])
        if lag>100:
            result["pacing_status"]="degraded"
            if result["outcome"]=="passed":result["outcome"]="partial"
        else:result["pacing_status"]="ok"
        return result

    # Preload verified local models once, outside measured runs.
    silero.get();smart.get()
    rows=[]
    with ThreadPoolExecutor(max_workers=4,thread_name_prefix="vad-bench") as pool:
        batcher=Instrumented(pool)
        try:
            for preset in plan["presets"]:
                for case,pcm,end,pause in items:
                    for c in plan["concurrency"]:
                        for r in range(plan["warmup"]+plan["repeats"]):
                            go=clock()+.03
                            rows.extend(await asyncio.gather(*(once(batcher,pcm,end,pause,preset,case,c,i+1,r+1,
                                r<plan["warmup"],go) for i in range(c))))
        finally:
            batcher.close()
    return rows


def native_child():
    # No URLs or API keys are sent to this process. Resolve only existing,
    # pinned artifacts; do not allow automatic download or Torch fallback.
    from vllm_omni.engine.duplex import vad, smart_turn, turn_detection, vad_batcher
    from huggingface_hub import try_to_load_from_cache
    req=json.loads(sys.stdin.buffer.read(4*1024*1024))
    plan=req["plan"]
    paths=[]
    for kind,mod,prefix,provider in (
        ("silero",vad,"SILERO_VAD",vad.SileroVADBackendProvider),
        ("smart",smart_turn,"SMART_TURN",smart_turn.SmartTurnBackendProvider)):
        path=req.get(kind+"_path") or try_to_load_from_cache(getattr(mod,prefix+"_REPO_ID"),
            getattr(mod,prefix+"_FILENAME"),revision=getattr(mod,prefix+"_REVISION"))
        if not isinstance(path,str) or not Path(path).is_file():
            raise ValueError("pinned_local_model_missing")
        paths.append(provider(model_path=path))
    items=[(x["case"],base64.b64decode(x["pcm"],validate=True),x["end"],x["pause"]) for x in req["fixtures"]]
    rows=asyncio.run(replay((vad_batcher.TurnDetectionBatcher,turn_detection.SemanticTurnDetector,
                             turn_detection.TurnDetectionConfig,vad.TurnScoreRequest),items,plan,paths))
    print(MARKER+json.dumps({"rows":rows,"native_identity":{
        "silero_sha256":vad.SILERO_VAD_SHA256,"smart_turn_sha256":smart_turn.SMART_TURN_SHA256,
        "turn_detection_source_sha256":hashlib.sha256(Path(turn_detection.__file__).read_bytes()).hexdigest(),
        "batcher_source_sha256":hashlib.sha256(Path(vad_batcher.__file__).read_bytes()).hexdigest()}},allow_nan=False),flush=True)


def from_report(path):
    with Path(path).open("rb") as f:
        content=f.read(64*1024*1024+1)
    if len(content)>64*1024*1024:raise ValueError("invalid_existing_report")
    d=json.loads(content)
    if not isinstance(d.get("rows"),list) or len(d["rows"])>1000:raise ValueError("invalid_existing_report")
    rows=[]
    for r in d["rows"]:
        if not isinstance(r,dict) or r.get("warmup"):continue
        if any(type(r.get(k)) is not int for k in ("requested_concurrency","client","round")):continue
        a=r.get("performance_analysis",{})
        m=a.get("milestones_ms",{})
        v=r.get("vad_effective") if r.get("vad_readback")=="confirmed" else None
        v={k:v[k] for k in ("candidate_silence_ms","max_silence_ms","completion_threshold",
                              "silence_duration_ms") if isinstance(v,dict) and type(v.get(k)) in (int,float)
                              and math.isfinite(v[k]) and 0<=v[k]<=30000}
        original=r.get("vad_effective") if r.get("vad_readback")=="confirmed" else {}
        if isinstance(original,dict) and original.get("type") in ("semantic_vad","server_vad"):
            v["type"]=original["type"]
        def duration(k):
            n=m.get(k)
            return n if type(n) in (int,float) and math.isfinite(n) and 0<=n<=120000 else None
        profile=r.get("profile") if r.get("profile") in ("api","local") else "unknown"
        label=json.dumps(v,sort_keys=True,separators=(",",":")) if v else "NOT_OBSERVED"
        rows.append({"preset":label,"case":"gateway_existing_"+profile,"concurrency":r["requested_concurrency"],
                     "client":r["client"],"round":r["round"],"downstream_outcome":r.get("outcome") if r.get("outcome") in
                     ("completed","failed","rejected","not_run") else "unknown","outcome":"passed" if v and r.get("outcome")=="completed" and
                     r.get("pacing_status")=="ok" and duration("client_speech_end_to_endpoint_ms") is not None else "partial",
                     "effective_vad":v,"pacing_status":r.get("pacing_status") if r.get("pacing_status") in ("ok","degraded") else "NOT_OBSERVED",
                     **dict.fromkeys(METRICS),
                     "client_speech_end_to_endpoint_ms":duration("client_speech_end_to_endpoint_ms"),
                     "client_endpoint_to_commit_ms":duration("client_endpoint_to_commit_ms")})
    return {"version":1,"mode":"existing_gateway_report","native_internal_phases":"NOT_OBSERVED",
            "rows":rows,"summary":summarize(rows)}


def write_report(report,path):
    path.mkdir(mode=0o700,parents=True,exist_ok=False)
    with (path/"report.json").open("x") as f:json.dump(report,f,ensure_ascii=False,allow_nan=False,indent=2)
    fields=("preset","case","concurrency","client","round","warmup","outcome","pacing_status",*METRICS)
    with (path/"turns.csv").open("x",newline="") as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore")
        w.writeheader();w.writerows(report["rows"])
    with (path/"candidates.csv").open("x",newline="") as f:
        fields=("preset","case","concurrency","client","round","warmup","candidate_audio_ms","silence_start_audio_ms","candidate_silence_elapsed_audio_ms",
                "queue_ms","compute_ms","features_ms","inference_ms","result_to_resume_ms","probability")
        w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore");w.writeheader()
        for row in report["rows"]:
            for c in row.get("candidates",[]):w.writerow({**row,**c})


def main(argv=None):
    from realtime_test_config import read_literal_file, ROOT
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--from-report",type=Path)
    p.add_argument("--preset",choices=(*PRESETS,"all"),default="all")
    p.add_argument("--pause-sample",type=int,help="Human-annotated incomplete clause boundary, inside the fixture")
    p.add_argument("--pause-ms",type=int,default=600)
    p.add_argument("--container",default="omniduplex-stages-head-1")
    p.add_argument("--silero-path",help="Explicit pinned model path inside container")
    p.add_argument("--smart-path",help="Explicit pinned model path inside container")
    args=p.parse_args(argv)
    if args.from_report:
        report=from_report(args.from_report)
        print(json.dumps(report,ensure_ascii=False,allow_nan=False,indent=2));return 0
    file=read_literal_file(ROOT/".env.test")
    def value(k,d=None): return os.environ.get(k,file.get(k,d))
    run=value("OD_TEST_RUN","0")
    if run not in ("0","1"):raise ValueError("invalid_run")
    if run=="1" and value("OD_TEST_CONFIRM_TARGET","0")!="1":raise ValueError("confirm_local_cpu_replay")
    conc=[int(x) for x in value("OD_PERF_CONCURRENCY","1").split(",")]
    repeats=int(value("OD_PERF_REPEATS","1"));warmup=int(value("OD_PERF_WARMUP","0"))
    tail=int(value("OD_PERF_TAIL_MS","3500"));end=int(value("OD_PERF_SPEECH_END_SAMPLE","0"))
    seconds=int(value("OD_PERF_MAX_RUN_SECONDS","180"))
    max_turns=int(value("OD_PERF_MAX_TURNS","64"))
    if not (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",args.container) and len(conc)<=3 and len(set(conc))==len(conc) and all(1<=x<=10 for x in conc)
            and 1<=repeats<=5 and 0<=warmup<=2 and 3200<=tail<=10000
            and 20<=seconds<=600 and 1<=max_turns<=1000 and 100<=args.pause_ms<=2000):
        raise ValueError("invalid_benchmark_bounds")
    if args.pause_sample is not None and not 0<args.pause_sample<end:
        raise ValueError("invalid_pause_annotation")
    presets=list(PRESETS) if args.preset=="all" else [args.preset]
    pcm=bounded_wav(ROOT/value("OD_PERF_WAV",""),end,tail)
    items=fixtures(pcm,end,tail,args.pause_sample,args.pause_ms)
    turns=sum(conc)*(warmup+repeats)*len(presets)*len(items)
    duration=sum(len(x[1])/2/RATE for x in items)*len(conc)*len(presets)*(warmup+repeats)
    if turns>max_turns or duration+5>seconds:raise ValueError("replay_budget_exceeded")
    plan={"presets":presets,"concurrency":conc,"repeats":repeats,"warmup":warmup,
          "planned_turns":turns,"scheduled_seconds":round(duration,3),"max_run_seconds":seconds,
          "fixture_sha256":hashlib.sha256(pcm).hexdigest(),"speech_end_sample":end,
          "tail_ms":tail,"frame_ms":20,"pause_ms":args.pause_ms,"cases":[x[0] for x in items],
          "fixtures":[{"case":k,"sha256":hashlib.sha256(x).hexdigest(),"speech_end_sample":e,"pause_sample":s}
                      for k,x,e,s in items],
          "network_requests":0,"resource_scope":"separate_native_cpu_process"}
    if run=="0":
        print(json.dumps({"mode":"dry_run","plan":plan},indent=2));return 0
    req={"plan":plan,"silero_path":args.silero_path,"smart_path":args.smart_path,
         "fixtures":[{"case":k,"pcm":base64.b64encode(x).decode(),"end":e,"pause":s} for k,x,e,s in items]}
    command=["docker","exec","-i","-e","HF_HUB_OFFLINE=1","-e","TRANSFORMERS_OFFLINE=1","-e","CUDA_VISIBLE_DEVICES=",
             args.container,"timeout","--kill-after=2s",str(seconds),"python","-c",
             Path(__file__).read_text(),"--native-child"]
    proc=subprocess.run(command,input=json.dumps(req).encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                        timeout=seconds+5,check=False)
    lines=[l for l in proc.stdout.decode(errors="replace").splitlines() if l.startswith(MARKER)]
    if proc.returncode or len(lines)!=1:
        if b"benchmark blocked: pinned_local_model_missing" in proc.stderr:raise ValueError("pinned_local_model_missing")
        raise ValueError("native_replay_failed_check_container_and_local_models")
    payload=json.loads(lines[0][len(MARKER):]);rows=payload["rows"]
    report={"version":1,"mode":"isolated_native_replay","plan":plan,"native_identity":payload.get("native_identity"),
            "client_gateway_endpoint_event":"NOT_OBSERVED","server_commit_and_emit":"NOT_OBSERVED",
            "rows":rows,"summary":summarize(rows)}
    path=ROOT/value("OD_TEST_REPORT_DIR","test-results")/"vad-performance"/("run-"+uuid.uuid4().hex)
    write_report(report,path)
    for g in report["summary"]:print(json.dumps(g,ensure_ascii=False))
    passed=len(rows)==turns and all(r["outcome"]=="passed" for r in rows if not r["warmup"])
    print(f"status={'complete' if passed else 'partial'}; report={path.name}")
    return 0 if passed else 1


if __name__=="__main__":
    try:
        if sys.argv[1:]==["--native-child"]:native_child()
        else:raise SystemExit(main())
    except Exception as exc:
        # Do not echo paths, raw audio, environmental credentials or tracebacks.
        print("benchmark blocked:",str(exc) if type(exc) is ValueError and
              str(exc) in {"invalid_wav_format","invalid_annotation","invalid_wav_or_nonzero_tail",
              "invalid_run","confirm_local_cpu_replay","invalid_benchmark_bounds","invalid_pause_annotation",
              "replay_budget_exceeded","pinned_local_model_missing","native_vad_config_not_applied",
              "native_replay_failed_check_container_and_local_models","invalid_existing_report"} else type(exc).__name__,file=sys.stderr)
        raise SystemExit(2)
