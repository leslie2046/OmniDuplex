"""Replay the pinned production detector/batcher with deterministic model scores.
Real ONNX artifact/serving performance remains a user-side measurement.
"""
import asyncio
import base64
import json
import logging
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import wave

ROOT=Path(__file__).resolve().parents[1]
SCRIPT=ROOT/"scripts/realtime-vad-performance.py"
M=runpy.run_path(str(SCRIPT))


class Entry(unittest.TestCase):
    def test_no_args_dry_run_uses_wav_and_reports_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/"fixture.wav"
            with wave.open(str(f),"wb") as w:
                w.setparams((1,2,16000,0,"NONE",""))
                w.writeframes(b"\x01\x00"*1600)
            env={**os.environ,"OD_TEST_RUN":"0","OD_PERF_WAV":str(f),
                 "OD_PERF_SPEECH_END_SAMPLE":"1600","OD_PERF_CONCURRENCY":"1",
                 "OD_PERF_REPEATS":"1","OD_PERF_WARMUP":"0","OD_PERF_MAX_TURNS":"9",
                 "OD_PERF_MAX_RUN_SECONDS":"180","OD_PERF_TAIL_MS":"3500"}
            r=subprocess.run([sys.executable,str(SCRIPT)],cwd=ROOT,env=env,capture_output=True,text=True,timeout=5)
            self.assertEqual(r.returncode,0,r.stderr)
            data=json.loads(r.stdout)
            self.assertEqual(data["plan"]["planned_turns"],9)
            self.assertEqual(data["plan"]["network_requests"],0)
            self.assertNotIn(str(f),r.stdout)
            env["OD_PERF_MAX_TURNS"]="8"
            r=subprocess.run([sys.executable,str(SCRIPT)],cwd=ROOT,env=env,capture_output=True,text=True,timeout=5)
            self.assertEqual(r.returncode,2)
            self.assertIn("replay_budget_exceeded",r.stderr)
    def test_host_replay_dispatch_and_report_without_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/"fixture.wav"
            with wave.open(str(f),"wb") as w:
                w.setparams((1,2,16000,0,"NONE",""))
                w.writeframes(b"\x01\x00"*1600)
            docker=Path(tmp)/"docker"
            docker.write_text("#!/usr/bin/env python3\n"+
                "import json,sys\n"+
                "assert sys.argv[1:3]==['exec','-i']\n"+
                "assert 'CUDA_VISIBLE_DEVICES=' in sys.argv\n"+
                "req=json.load(sys.stdin)\n"+
                "assert 'PRIVATE_KEY' not in json.dumps(req)\n"+
                "assert req['plan']['network_requests']==0\n"+
                "rows=[{'preset':'balanced','case':x['case'],'concurrency':1,'client':1,'round':1,'warmup':False,'outcome':'passed'} for x in req['fixtures']]\n"+
                "print('OD_VAD_REPORT '+json.dumps({'rows':rows,'native_identity':{}}))\n")
            docker.chmod(0o700)
            env={**os.environ,"PATH":str(tmp)+os.pathsep+os.environ["PATH"],
                 "OD_TEST_RUN":"1","OD_TEST_CONFIRM_TARGET":"1","OD_PERF_API_KEY":"PRIVATE_KEY",
                 "OD_PERF_WAV":str(f),"OD_PERF_SPEECH_END_SAMPLE":"1600","OD_PERF_CONCURRENCY":"1",
                 "OD_PERF_REPEATS":"1","OD_PERF_WARMUP":"0","OD_PERF_MAX_TURNS":"3",
                 "OD_PERF_MAX_RUN_SECONDS":"180","OD_PERF_TAIL_MS":"3500","OD_TEST_REPORT_DIR":tmp}
            r=subprocess.run([sys.executable,str(SCRIPT),"--preset","balanced"],cwd=ROOT,
                             env=env,capture_output=True,text=True,timeout=5)
            self.assertEqual(r.returncode,0,r.stderr)
            self.assertIn("status=complete",r.stdout)
            self.assertNotIn("PRIVATE_KEY",r.stdout)
            paths=list((Path(tmp)/"vad-performance").glob("run-*"))
            self.assertEqual(len(paths),1)
            self.assertEqual(sorted(x.name for x in paths[0].iterdir()),["candidates.csv","report.json","turns.csv"])
            self.assertEqual(len(json.loads((paths[0]/"report.json").read_text())["rows"]),3)

    def test_existing_projection_preserves_unobserved(self):
        r={"warmup":False,"outcome":"completed","requested_concurrency":1,"client":1,"round":1,
           "vad_readback":"confirmed","vad_effective":{"type":"semantic_vad","candidate_silence_ms":500,
           "max_silence_ms":1500,"secret":"PRIVATE"},"pacing_status":"ok",
           "performance_analysis":{"milestones_ms":{"client_speech_end_to_endpoint_ms":1324,"client_endpoint_to_commit_ms":2}}}
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/"report.json";f.write_text(json.dumps({"rows":[r]}))
            p=subprocess.run([sys.executable,str(SCRIPT),"--from-report",str(f)],capture_output=True,text=True,timeout=5)
            self.assertEqual(p.returncode,0,p.stderr)
            d=json.loads(p.stdout)
            self.assertNotIn("PRIVATE",p.stdout)
            self.assertEqual(d["summary"][0]["metrics"]["client_speech_end_to_endpoint_ms"]["p50_ms"],1324)
            self.assertIsNone(d["rows"][0]["smart_turn_compute_ms"])


class PinnedReplay(unittest.TestCase):
    def test_pinned_batcher_natural_incomplete_pause_and_silence(self):
        source=os.environ.get("OMNI_VAD_PINNED_SOURCE")
        if not source:self.skipTest("exact patched upstream VAD source not provided")
        import numpy as np
        # Avoid importing heavyweight vLLM runtime; import only exact shipped
        # detector/batcher source, with deterministic synthetic score backends.
        import importlib
        root=Path(source)
        packages={}
        for name,folder in (("vllm_omni",root),("vllm_omni.engine",root/"engine"),
                            ("vllm_omni.engine.duplex",root/"engine/duplex")):
            m=types.ModuleType(name);m.__path__=[str(folder)];packages[name]=m
        vl=types.ModuleType("vllm");vl.__path__=[]
        lg=types.ModuleType("vllm.logger");lg.init_logger=logging.getLogger
        packages.update({"vllm":vl,"vllm.logger":lg,"pybase64":base64})
        with patch.dict(sys.modules,packages):
            vad=importlib.import_module("vllm_omni.engine.duplex.vad")
            t=importlib.import_module("vllm_omni.engine.duplex.turn_detection")
            b=importlib.import_module("vllm_omni.engine.duplex.vad_batcher")
            class Silero:
                def get(self):return self
                def new_state(self):return None
                def infer(self,frame,state):
                    return (0.97 if np.max(np.abs(frame))>.02 else .01),state
                def infer_batch(self,frames,states):
                    rows=[self.infer(f,s) for f,s in zip(frames,states)]
                    return [x[0] for x in rows],[x[1] for x in rows]
            class Smart:
                def get(self):return self
                def features(self,window):return window
                def score(self,features):return .95 if np.max(np.abs(features))>.07 else .05
                def predict(self,window):return self.score(self.features(window))
            speech=struct.pack("<h",1200)*6400+struct.pack("<h",3000)*6400
            data=speech+bytes(32000)
            mid=6400
            items=[("natural",data,12800,None),("annotated_mid_pause",speech[:2*mid]+bytes(600*32)+speech[2*mid:]+bytes(32000),22400,mid),
                   ("silence",bytes(32000),None,None)]
            plan={"presets":["fast"],"concurrency":[2],"repeats":1,"warmup":0,"pause_ms":600}
            rows=asyncio.run(M["replay"]((b.TurnDetectionBatcher,t.SemanticTurnDetector,t.TurnDetectionConfig,vad.TurnScoreRequest),
                                         items,plan,(Silero(),Smart())))
            self.assertEqual(len(rows),6)
            self.assertTrue(all(r["outcome"]=="passed" for r in rows),rows)
            for row in rows:
                if row["case"]=="annotated_mid_pause":
                    self.assertTrue(row["pause_candidate_observed"])
                    self.assertEqual(len(row["endpoints"]),1)
                    self.assertEqual([e["probability"] for e in row["candidates"]],[.05,.95])
                if row["case"]!="silence":
                    self.assertGreater(row["speech_end_to_endpoint_audio_ms"],0)
                    self.assertTrue(all(row[k] is not None for k in ("smart_turn_queue_ms","smart_turn_features_ms",
                                    "smart_turn_inference_ms","smart_turn_result_to_resume_ms")))
                else:self.assertIsNone(row["speech_end_to_endpoint_audio_ms"])
                self.assertIsNone(row["client_speech_end_to_endpoint_ms"])
