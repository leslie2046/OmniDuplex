"""Offline fixtures and real-loopback public WS benchmark tests."""
import asyncio
import base64
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
import wave

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "realtime-performance.py"
spec = importlib.util.spec_from_file_location("realtime_performance", SCRIPT)
bench = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = bench
spec.loader.exec_module(bench)


class VADReadbackTests(unittest.TestCase):
    def test_application_fast_and_balanced_without_request_override(self):
        for values in ((300,900),(500,1500),(1000,3000)):
            turn={"type":"semantic_vad","create_response":True,"interrupt_response":False,
                  "candidate_silence_ms":values[0],"max_silence_ms":values[1],"completion_threshold":.5}
            for location, session in (("top_level",{"turn_detection":turn}),
                                      ("audio_input",{"audio":{"input":{"turn_detection":turn}}}),
                                      ("both",{"turn_detection":turn,"audio":{"input":{"turn_detection":turn}}})):
                with self.subTest(values=values,location=location):
                    result=bench.vad_readback(session)
                    self.assertEqual(result["vad_readback"],"confirmed")
                    self.assertEqual(result["vad_readback_location"],location)
                    self.assertEqual(result["vad_effective"],turn)
        client=bench.Client("ws://fixture","od_sk_fixture","api",SimpleNamespace(max_output_tokens=128))
        request=client.requested_session()
        self.assertNotIn("turn_detection",request)
        self.assertNotIn("turn_detection",request["audio"]["input"])
        self.assertIs(request["extra_body"]["auto_response"],False)

    def test_missing_partial_or_untrusted_data_not_claimed(self):
        self.assertEqual(bench.vad_readback({})["vad_readback"],"NOT_OBSERVED")
        partial=bench.vad_readback({"turn_detection":{"type":"semantic_vad","eagerness":"auto",
                                                      "create_response":True,"other":"PRIVATE"}})
        self.assertEqual(partial["vad_readback"],"partial")
        self.assertNotIn("PRIVATE",json.dumps(partial))
        self.assertEqual(partial["vad_effective"],{"type":"semantic_vad","create_response":True,"eagerness":"auto"})
        server=bench.vad_readback({"turn_detection":{"type":"server_vad","create_response":True,
                                     "silence_duration_ms":400,"threshold":.5,"prefix_padding_ms":250}})
        self.assertEqual(server["vad_readback"],"confirmed")
        self.assertEqual(server["vad_effective"]["type"],"server_vad")

    def test_conflict_disabled_and_malformed_block_before_audio(self):
        fast={"type":"semantic_vad","candidate_silence_ms":300,"max_silence_ms":900,
              "completion_threshold":.5,"create_response":True}
        for bad in (None,False,[],{"type":"unknown"},{"type":"semantic_vad","create_response":False},
                    {**fast,"create_response":1},{**fast,"candidate_silence_ms":8001},
                    {**fast,"max_silence_ms":100},{**fast,"completion_threshold":True},
                    {**fast,"completion_threshold":float("nan")}, {**fast,"completion_threshold":10**400},
                    {**fast,"silence_duration_ms":300}):
            self.assertEqual(bench.vad_readback({"turn_detection":bad})["vad_readback"],"blocked")
        conflict={"turn_detection":fast,"audio":{"input":{"turn_detection":{**fast,"max_silence_ms":1500}}}}
        self.assertEqual(bench.vad_readback(conflict)["vad_readback_reason"],"conflict")



def stage_fixture(profile, *, missing=False):
    return {sid: {"omni_observed_submit_ms": 10, "omni_observed_first_ms": 20,
                  "omni_observed_finish_ms": 40,
                  **({"omni_codec_first_ms": 20} if sid == "3" else {}),
                  **({"omni_codec_recv_ms": 12} if sid == "4" else {}),
                  **({"omni_api_asr_completed": True} if sid == "0" and profile == "api" else {})}
            for sid in bench.STAGES[profile] if not (missing and sid == "1")}


def trace(profile, rid="raw-response-secret", inp="raw-input-secret", session="raw-session-secret",
          *, missing=False, truncated=False):
    return {"id": bench.ref(session, "response", rid),
            "input_ref": bench.ref(session, "input", inp), "session_id": session,
            "origin": "asr", "status": "completed", "ttft_ms": 30, "ttfa_ms": 90,
            "endpoint_to_audio_ms": 120, "trace_detail": {
                "native_requests_truncated": truncated,
                "native_requests": [{"request_ref": "a"*64, "stages": stage_fixture(profile, missing=missing)}]},
            "transcript": "untrusted-private-prompt"}


class Units(unittest.TestCase):
    def test_annotation_split_and_exact_tail(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"a.wav"
            with wave.open(str(path), "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                wav.writeframes(b"\x01\0"*321 + b"\0\0"*19)
            f = bench.load_audio(path, 321, 2000)
            self.assertEqual(f.frames, 32321)
            self.assertEqual([n for n, _ in f.chunks()][:3], [320, 321, 641])
            self.assertEqual(b"".join(b for _, b in f.chunks()), f.pcm)
            with self.assertRaisesRegex(bench.Check, "nonzero_annotated_tail"):
                bench.load_audio(path, 320, 2000)

    def test_exact_correlated_trace_no_raw_ids_and_per_stage_clock(self):
        data = trace("local")
        self.assertIsNone(bench.match_trace("local", data, "other", "raw-input-secret"))
        self.assertEqual(bench.match_trace("local", data, "raw-response-secret", "other")["status"], "UNLINKED")
        result = bench.match_trace("local", data, "raw-response-secret", "raw-input-secret")
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["gateway_ttfa_ms"], 90)
        self.assertEqual(result["stages"][4]["first_output_ms"], 8)
        self.assertEqual(result["stages"][4]["total_ms"], 28)
        self.assertNotIn("secret", json.dumps(result))
        self.assertNotIn("untrusted", json.dumps(result))

    def test_missing_and_finish_order(self):
        data = trace("api", missing=True, truncated=True)
        data["trace_detail"]["native_requests"][0]["stages"]["5"]["omni_observed_finish_ms"] = 11
        result = bench.match_trace("api", data, "raw-response-secret", "raw-input-secret")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["stages"][-1]["observation"], "NOT_OBSERVED")
        tts = next(r for r in result["stages"] if r["stage_id"] == "5")
        self.assertEqual(tts["first_output_ms"], 10)
        self.assertIsNone(tts["total_ms"])

    def test_requests_independent_no_aggregate_fallback(self):
        data = trace("local")
        data["trace_detail"]["native_requests"] += [{"request_ref": "b"*64,
            "stages": {"2": {"omni_observed_submit_ms": 100, "omni_observed_finish_ms": 125}}}]
        result = bench.match_trace("local", data, "raw-response-secret", "raw-input-secret")
        rows = [r for r in result["stages"] if r["stage_id"] == "2"]
        self.assertEqual([r["total_ms"] for r in rows], [30, 25])
        self.assertEqual([r["first_output_ms"] for r in rows], [10, None])
        data["trace_detail"] = {}
        data["stages"] = stage_fixture("local")
        self.assertIsNone(bench.match_trace("local", data, "raw-response-secret", "raw-input-secret")["stages"][0]["total_ms"])

    def test_bad_route_and_malformed_trace(self):
        with self.assertRaisesRegex(bench.Check, "unexpected_stage"):
            bench.match_trace("api", trace("local"), "raw-response-secret", "raw-input-secret")
        data = trace("local")
        data["trace_detail"]["native_requests"] *= 2
        self.assertEqual(bench.match_trace("local", data, "raw-response-secret", "raw-input-secret")["status"], "partial")

    def test_statistics_exclude_warmup_failure_and_distinct_actual_concurrency(self):
        args = SimpleNamespace(concurrency=[2], warmup=1, repeats=1)
        rows = bench.make_rows(args)
        for r in rows:
            r["e2e_ttfa_estimate_ms"] = 10000 if r["warmup"] else 30
            r["outcome"] = "completed"
            r["admitted_concurrency"] = 2
        rows[2]["outcome"] = "failed"
        rows[2]["e2e_ttfa_estimate_ms"] = 1
        local = next(g for g in bench.summarize(rows) if g["profile"] == "local")
        self.assertEqual(local["attempts"], 2)
        self.assertEqual(local["e2e_ttfa_estimate_ms"]["n"], 1)
        self.assertEqual(local["e2e_ttfa_estimate_ms"]["p95_ms"], 30)
        self.assertEqual(local["stages"][0]["total_ms"]["n"], 0)
        self.assertIsNone(local["stages"][0]["total_ms"]["p95_ms"])
        self.assertEqual(bench.describe([1, 2, 3])["p95_ms"], 3)

    def test_cache_ws_classification_is_observation_not_round(self):
        observed=[]
        for cache_hit in (False,True):
            for ws_reused in (False,True):
                value=trace("api")
                detail=value["trace_detail"]
                detail["gateway"]={"endpoint_ms":0,"input_ms":30,"response_created_ms":10,
                    "first_text_ms":60,"first_audio_ms":120,"response_end_ms":150}
                stage=detail["native_requests"][0]["stages"]["5"]
                stage.update(omni_api_tts_config_cache_hit=cache_hit,omni_api_tts_ws_reused=ws_reused,
                    omni_api_tts_provider_first_text_ms=100,omni_api_tts_provider_first_audio_ms=250,
                    omni_api_tts_provider_text_to_audio_ms=150)
                result=bench.match_trace("api",value,"raw-response-secret","raw-input-secret")
                a=result["performance_analysis"]
                self.assertEqual(a["config_cache"],"warm" if cache_hit else "cold")
                self.assertEqual(a["provider_ws"],"reused" if ws_reused else "fresh")
                self.assertEqual(a["milestones_ms"]["worker_text_to_pcm_ms"],150)
                self.assertEqual(a["milestones_ms"]["gateway_endpoint_to_asr_final_ms"],30)
                self.assertIsNone(a["milestones_ms"]["gateway_asr_final_to_response_created_ms"])
                # All four cases share the SAME client round: ordinal is
                # not a cache or provider connection observation.
                observed.append({"sample":len(observed)+1,"profile":"api","requested_concurrency":4,
                    "admitted_concurrency":4,"round":1,"client":len(observed)+1,"warmup":False,
                    "outcome":"completed","reason":None,"e2e_ttfa_estimate_ms":(len(observed)+1)*100,
                    **result})
        report=bench.analysis_summary(observed)
        self.assertEqual(report["tts_state_coverage"][0]["status"],"complete")
        self.assertEqual(len(report["tts_state_coverage"][0]["observed_completed_states"]),4)
        groups=report["groups"]
        states=[g for g in groups if g["cohort"]=="tts_state"]
        self.assertEqual([(g["config_cache"],g["provider_ws"],g["completed"]) for g in states],
            [("cold","fresh",1),("cold","reused",1),("warm","fresh",1),("warm","reused",1)])
        self.assertEqual([g["metrics"]["e2e_ttfa_estimate_ms"]["p50_ms"] for g in states],[100,200,300,400])
        self.assertTrue(all(g["metrics"]["worker_text_to_pcm_ms"]["n"]==1 for g in states))
        self.assertNotIn("secret",json.dumps(groups))
        self.assertNotIn("untrusted",json.dumps(groups))

    def test_missing_invalid_multiple_requests_and_old_report_unknown(self):
        data=trace("api")
        stage=data["trace_detail"]["native_requests"][0]["stages"]["5"]
        stage.update(omni_api_tts_config_cache_hit="hit",omni_api_tts_ws_reused=0,
            omni_api_tts_provider_first_text_ms=20,omni_api_tts_provider_first_audio_ms=10,
            omni_api_tts_provider_text_to_audio_ms=1,secret="private")
        a=bench.match_trace("api",data,"raw-response-secret","raw-input-secret")["performance_analysis"]
        self.assertEqual((a["config_cache"],a["provider_ws"]),("unknown","unknown"))
        self.assertIsNone(a["milestones_ms"]["worker_first_pcm_ms"])
        self.assertNotIn("private",json.dumps(a))
        stage.update(omni_api_tts_config_cache_hit=False,omni_api_tts_ws_reused=True)
        data["trace_detail"]["native_requests_truncated"]=True
        a=bench.match_trace("api",data,"raw-response-secret","raw-input-secret")["performance_analysis"]
        self.assertEqual(a["tts_state_evidence"],"native_requests_incomplete")
        self.assertEqual(a["config_cache"],"unknown")
        data["trace_detail"]["native_requests_truncated"]=False
        data["trace_detail"]["native_requests"].append({"request_ref":"b"*64,"stages":{"5":stage}})
        a=bench.match_trace("api",data,"raw-response-secret","raw-input-secret")["performance_analysis"]
        self.assertEqual(a["tts_state_evidence"],"multiple_stage5_requests")
        self.assertEqual(len(a["native_tts_requests"]),2)
        self.assertEqual(a["provider_ws"],"unknown")
        self.assertNotIn("performance_analysis",bench.match_trace("api",data,"raw-response-secret","wrong"))
        old={"sample":1,"profile":"api","requested_concurrency":1,"admitted_concurrency":1,
             "round":50,"warmup":False,"outcome":"completed","reason":None,"e2e_ttfa_estimate_ms":100}
        failed={**old,"sample":2,"round":51,"outcome":"failed","reason":"timeout","e2e_ttfa_estimate_ms":1}
        warmup={**old,"sample":3,"warmup":True,"e2e_ttfa_estimate_ms":9000}
        report=bench.analysis_summary([old,failed,warmup])
        self.assertEqual(report["tts_state_coverage"][0]["status"],"NOT_OBSERVED")
        self.assertEqual(report["tts_state_coverage"][0]["unknown_attempts"],2)
        groups=report["groups"]
        states=[g for g in groups if g["cohort"]=="tts_state"]
        self.assertEqual(len(states),5)
        self.assertTrue(all(g["attempts"]==0 and g["metrics"]["e2e_ttfa_estimate_ms"]["p95_ms"] is None for g in states[:4]))
        unknown=states[-1]
        self.assertEqual((unknown["config_cache"],unknown["provider_ws"]),("unknown","unknown"))
        self.assertEqual((unknown["attempts"],unknown["completed"],unknown["metrics"]["e2e_ttfa_estimate_ms"]["n"]),(2,1,1))
        self.assertEqual(unknown["outcomes"],{"completed":1,"failed":1})
        self.assertEqual(unknown["metrics"]["e2e_ttfa_estimate_ms"]["p95_ms"],100)

    def test_owned_partial_and_client_timing_no_clock_or_id_mix(self):
        owned=bench.OwnedInputMilestones()
        def event(kind,t,item="current",**attrs):owned.observe({"type":kind,"item_id":item,**attrs},t)
        event("input_audio_buffer.speech_started",1.1)
        event("input_audio_buffer.speech_stopped",1.3,"late-other")
        event("input_audio_buffer.speech_stopped",1.7)
        event("input_audio_buffer.committed",1.8)
        event("conversation.item.input_audio_transcription.partial",1.2,"late-other",revision=1,
              discarded=False,partial_transcript="private other")
        event("conversation.item.input_audio_transcription.partial",1.35,revision=1,discarded=False,
              partial_transcript="private text")
        # Conflicting public item aliases are ignored.
        event("input_audio_buffer.committed",1.1,input_item_id="foreign")
        stamps={"first_send":1.0,"speech_end":1.5,"asr_final":2,"analysis_asr_final":2,"response_created":1.9,
                "first_text":2.2,"first_valid_pcm":2.3,"done":2.5}
        row={"profile":"api","performance_analysis":bench.blank_analysis("api")}
        bench.finish_analysis(row,1,stamps,owned,"current",set(),{"current"})
        a=row["performance_analysis"];m=a["milestones_ms"]
        self.assertEqual(a["asr_mode"],"streaming")
        self.assertEqual(a["asr_mode_evidence"],"matched_public_partial")
        self.assertEqual(m["client_speech_end_to_endpoint_ms"],200)
        self.assertEqual(m["client_speech_end_to_commit_ms"],300)
        self.assertEqual(m["client_commit_to_asr_final_ms"],200)
        self.assertEqual(m["client_partial_lead_to_speech_end_ms"],150)
        self.assertEqual(m["client_asr_final_to_first_text_ms"],200)
        self.assertEqual(m["client_first_text_to_first_pcm_ms"],100)
        self.assertIsNone(m["gateway_endpoint_to_asr_final_ms"])
        self.assertNotIn("private",json.dumps(row))
        empty={"profile":"api"}
        bench.finish_analysis(empty,1,stamps,bench.OwnedInputMilestones(),"current",set(),{"other"})
        self.assertEqual(empty["performance_analysis"]["asr_mode"],"unknown")
        self.assertIsNone(empty["performance_analysis"]["milestones_ms"]["client_asr_final_to_first_text_ms"])
        # Explicit batch cannot be invented from no partial; actual server
        # flag plus a contradictory same-input partial is marked unknown.
        batch=trace("api")
        batch["trace_detail"]["native_requests"][0]["stages"]["0"]["omni_asr_streaming"]=False
        match=bench.match_trace("api",batch,"raw-response-secret","raw-input-secret")
        self.assertEqual(match["performance_analysis"]["asr_mode"],"batch")
        row={"profile":"api",**match}
        bench.finish_analysis(row,1,stamps,owned,"current",set(),{"current"})
        self.assertEqual(row["performance_analysis"]["asr_mode_evidence"],"conflicting_observations")
        self.assertEqual(row["performance_analysis"]["asr_mode"],"unknown")
        for prior,refs,reason in (({"current"},{"current"},"reused_or_unconfirmed_input"),
                                  (set(),{"other"},"conflicting_response_ownership")):
            row={"profile":"api",**bench.match_trace("api",batch,"raw-response-secret","raw-input-secret")}
            bench.finish_analysis(row,1,stamps,owned,"current",prior,refs)
            self.assertEqual(row["performance_analysis"]["trace_association"],reason)
            self.assertEqual(row["performance_analysis"]["config_cache"],"unknown")
            self.assertIsNone(row["performance_analysis"]["milestones_ms"]["gateway_endpoint_to_asr_final_ms"])
        event("conversation.item.input_audio_transcription.partial",1.45,revision=2,discarded=True,
              partial_transcript="")
        discarded={"profile":"api"}
        bench.finish_analysis(discarded,1,stamps,owned,"current",set(),{"current"})
        self.assertFalse(discarded["performance_analysis"]["partial_observed"])

    def test_failed_trace_before_terminal_keeps_observed_state_not_latency(self):
        data=trace("api")
        data["status"]="failed"
        stage=data["trace_detail"]["native_requests"][0]["stages"]["5"]
        stage.update(omni_api_tts_config_cache_hit=True,omni_api_tts_ws_reused=False)
        a=bench.matched_failed_analysis("api",[data],"raw-response-secret","raw-input-secret","failed")
        self.assertEqual((a["config_cache"],a["provider_ws"]),("warm","fresh"))
        self.assertIsNone(bench.matched_failed_analysis("api",[data],"other","raw-input-secret","failed"))
        self.assertIsNone(bench.matched_failed_analysis("api",[data],"raw-response-secret","raw-input-secret","cancelled"))
        self.assertNotIn("secret",json.dumps(a))

    def test_bounded_plan_and_url(self):
        args = SimpleNamespace(concurrency=[1, 2], warmup=1, repeats=2, max_turns=17)
        f = bench.Fixture(b"\x01\0"*2, 1, 1)
        with self.assertRaisesRegex(bench.Check, "turn_budget_exceeded"):
            bench.plan(args, f)
        for url in ("ws://public.example/v1/realtime", "https://test/v1/realtime",
                    "wss://test/v1/realtime?token=private", "wss://a:key@test/v1/realtime"):
            with self.assertRaises(bench.Check):
                bench.validate_url(url)

    def test_protocol_query_and_utf8_wire_bucket(self):
        base="wss://test/v1/realtime?model=cascade"
        self.assertEqual(bench.protocol_url(base),base+"&protocol=od-v2&diagnostics=performance")
        with self.assertRaisesRegex(bench.Check,"invalid_target"):
            bench.protocol_url(base+"&diagnostics=performance")
        traffic=bench.empty_wire_traffic()
        raw='{ "type":"response.output_audio_transcript.delta","delta":"中文" }'
        bench.count_wire(traffic,"downstream","response.output_audio_transcript.delta",len(raw.encode("utf-8")))
        bench.count_wire(traffic,"downstream","private-event-name",10)
        self.assertEqual(traffic["downstream"]["response.output_audio_transcript.delta"],
                         {"count":1,"utf8_bytes":len(raw)+4})
        self.assertEqual(traffic["downstream"]["other"],{"count":1,"utf8_bytes":10})
        self.assertNotIn("private-event-name",str(traffic))

    def test_reporting_no_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)/"report"
            row = {"sample": 1, "profile": "local", "requested_concurrency": 1, "admitted_concurrency": 1,
                   "round": 1, "client": 1, "warmup": False, "stages": []}
            bench.write_report({"rows":[row]}, target)
            self.assertEqual(set(x.name for x in target.iterdir()), {"report.json","turns.csv","stages.csv","summary.csv"})
            self.assertEqual(os.stat(target/"report.json").st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                bench.write_report({"rows":[]}, target)


class Loopback(unittest.IsolatedAsyncioTestCase):
    async def test_matrix_actual_protocol_rounds_association_and_overlap(self):
        from websockets.asyncio.server import serve
        connections = {"local": 0, "api": 0}
        explicit = {"local": 0, "api": 0}
        active = {"local": 0, "api": 0}
        max_active = {"local": 0, "api": 0}
        frames = {}
        key_local, key_api = "od_sk_local-fixture", "od_sk_api-fixture"
        fixture = bench.Fixture(b"\x01\0"*321+b"\0\0"*320,321,320)
        async def handler(ws):
            key = ws.request.headers.get("Authorization")
            profile = "local" if key == "Bearer "+key_local else "api"
            self.assertIn(key, ("Bearer "+key_local,"Bearer "+key_api))
            connections[profile] += 1
            index = connections[profile]
            session = f"{profile}-private-session-{index}"
            config = json.loads(await ws.recv())
            self.assertEqual(config["type"],"session.update")
            body = config["session"]
            self.assertIn("protocol=od-v2&diagnostics=performance", ws.request.path)
            self.assertEqual(body["type"], "realtime")
            self.assertEqual(body["output_modalities"], ["audio"])
            self.assertEqual(body["audio"]["input"]["format"], {"type":"audio/pcm","rate":16000})
            self.assertEqual(body["audio"]["output"]["format"], {"type":"audio/pcm","rate":24000})
            self.assertNotIn("modalities", body)
            self.assertNotIn("turn_detection", body)
            self.assertNotIn("max_tokens", body)
            self.assertNotIn("turn_detection", body["audio"]["input"])
            self.assertIs(body["extra_body"]["auto_response"], False)
            self.assertEqual(body["playback_commit_policy"], "ack_only")
            # Echo the adopted application choice, not the client's payload.
            body["turn_detection"] = {"type":"semantic_vad", "create_response":True,
                                       "candidate_silence_ms":300,"max_silence_ms":900,"completion_threshold":.5}
            for typ in ("session.created", "session.updated"):
                await ws.send(json.dumps({"type":typ,"session":{"id":session,**body}}))
            total, round_index, replied = 0, 0, False
            try:
                async for raw in ws:
                    event=json.loads(raw)
                    if event["type"] == "session.close":
                        explicit[profile] += 1
                        await ws.send(json.dumps({"type":"session.closed", "session_id":session, "reason":"client_close"}))
                        break
                    if event["type"] == "playback.ack":
                        self.assertGreater(event["played_ms"],0)
                        continue
                    self.assertEqual(event["type"],"input_audio_buffer.append")
                    data=base64.b64decode(event["audio"],validate=True)
                    if total%fixture.frames == 0:
                        active[profile] += 1
                        max_active[profile] = max(max_active[profile],active[profile])
                        round_index += 1
                        replied=False
                        # Pinned protocol Listen._wire_fields: details in metadata,
                        # no response_id before the detector hears the user.
                        await ws.send(json.dumps({"type":"response.listen", "session_id":session, "epoch":0,
                            "response":{"object":"realtime.response","status":"listening","metadata":{
                                "type":"response.listen","session_id":session,"epoch":0,"reason":"silence_or_noise"}}}))
                        await ws.send(json.dumps({"type":"response.listen","response":{
                            "object":"realtime.response","status":"listening","metadata":{}}}))
                        await ws.send(json.dumps({"type":"input_audio_buffer.speech_started","audio_start_ms":0,
                                                   "item_id":f"{session}-input-{round_index}"}))
                    total += len(data)//2
                    self.assertEqual(event["audio_end_ms"], total/16)
                    frames[(session,round_index)] = frames.get((session,round_index),b"")+data
                    if (total%fixture.frames == fixture.speech_end_sample) and not replied:
                        inp=f"{session}-input-{round_index}"
                        rid=f"{session}-response-{round_index}"
                        await asyncio.sleep(.005)
                        # Public ASR snapshots can be revised. Only the final
                        # transcription is the performance correlation anchor.
                        partials=[{"type":"conversation.item.input_audio_transcription.partial","item_id":inp,
                                   "content_index":0,"partial_transcript":"private draft","revision":1,"discarded":False},
                                  {"type":"conversation.item.input_audio_transcription.partial","item_id":inp,
                                   "content_index":0,"partial_transcript":"private revised draft","revision":2,"discarded":False}] if profile == "api" else []
                        observed_trace=trace(profile,rid,inp,session)
                        if profile=="api":
                            stage=observed_trace["trace_detail"]["native_requests"][0]["stages"]["5"]
                            # Four combinations deliberately independent of SDK
                            # reuse: even the third round may open a new WS.
                            stage.update(omni_api_tts_config_cache_hit=round_index==3,
                                omni_api_tts_ws_reused=index==2,
                                omni_api_tts_provider_first_text_ms=100,
                                omni_api_tts_provider_first_audio_ms=250,
                                omni_api_tts_provider_text_to_audio_ms=150)
                        events=partials+[{"type":"input_audio_buffer.speech_stopped","audio_end_ms":20,"item_id":inp},
                                {"type":"input_audio_buffer.committed","item_id":inp,"previous_item_id":None,
                                 "event":{"type":"input.committed","realtime_item_id":inp}},
                                {"type":"response.created","response_id":rid,"response":{"id":rid,"status":"in_progress","output_modalities":["audio"],
                                 "metadata":{"duplex_event":{"type":"response.created","input_item_id":inp}}}},
                                {"type":"conversation.item.input_audio_transcription.completed","item_id":inp,"content_index":0,"transcript":"private"},
                                {"type":"response.output_audio_transcript.delta","response_id":rid,"item_id":"private-output",
                                 "output_index":0,"content_index":0,"delta":"测试文本"},
                                {"type":"response.output_audio.delta","response_id":rid,"item_id":"private-output",
                                 "output_index":0,"content_index":0,"format":"pcm16","sample_rate_hz":24000,
                                 "delta":base64.b64encode(b"\x01\0"*100).decode()},
                                {"type":"response.output_audio_transcript.delta","response_id":rid,"item_id":"private-output",
                                 "output_index":0,"content_index":0,"delta":""},
                                {"type":"response.output_audio_transcript.done","response_id":rid,"item_id":"private-output",
                                 "output_index":0,"content_index":0,"transcript":"private"},
                                {"type":"response.done","response_id":rid,"response":{"id":rid,"status":"completed","output":[]}},
                                {"type":"console.performance.response","trace":observed_trace}]
                        for e in events:
                            await ws.send(json.dumps(e))
                        replied=True
                    if total%fixture.frames == 0:
                        active[profile] -= 1
            except (ConnectionError, asyncio.CancelledError):
                pass
        async with serve(handler,"127.0.0.1",0) as server:
            url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
            args=SimpleNamespace(url=url, concurrency=[2], warmup=1, repeats=2, timeout=2,
                                 trace_grace=.2,max_output_tokens=128,max_output_seconds=30)
            rows=bench.make_rows(args)
            result=await bench.run_matrix(args,fixture,{"local":key_local,"api":key_api},rows)
        self.assertEqual(result,"finished")
        self.assertEqual(connections,{"local":2,"api":2})
        self.assertEqual(explicit, {"local":2,"api":2})
        self.assertTrue(all(r["session_close_status"]=="confirmed" for r in rows))
        self.assertTrue(all(r["turn_based_readback"]=="confirmed" and r["audio_format_readback"]=="confirmed" for r in rows))
        self.assertEqual(len([r for r in rows if "connection_wire_traffic" in r]),4)
        traffic=bench.aggregate_wire(rows)
        self.assertEqual(traffic["upstream"]["session.update"]["count"],4)
        self.assertEqual(traffic["upstream"]["session.close"]["count"],4)
        self.assertEqual(traffic["upstream"]["input_audio_buffer.append"]["count"],36)
        self.assertEqual(traffic["downstream"]["response.listen"]["count"],24)
        self.assertEqual(traffic["downstream"]["response.done"]["count"],12)
        self.assertEqual(len(bench.aggregate_wire_groups(rows)),2)
        self.assertNotIn("测试文本",json.dumps(traffic, ensure_ascii=False))
        self.assertTrue(all(r["diagnostics"]["silence_or_noise_events"]==1 for r in rows))
        self.assertTrue(all(r["diagnostics"]["unassociated_pre_input_listen_events"]==1 for r in rows))
        self.assertTrue(all(r["diagnostics"]["received_event_counts"]["input_audio_buffer.committed"]==1 for r in rows))
        self.assertTrue(all(r["diagnostics"]["final_transcript_nonempty"] and r["diagnostics"]["input_feed_complete"] for r in rows))
        self.assertEqual(max_active,{"local":2,"api":2})
        self.assertTrue(all(pcm == fixture.pcm for pcm in frames.values()))
        self.assertEqual(len(rows),12)
        self.assertTrue(all(r["outcome"]=="completed" and r["metrics_status"]=="complete" for r in rows), rows)
        self.assertTrue(all(r["vad_readback"]=="confirmed" and r["vad_effective"]["candidate_silence_ms"]==300
                            and r["vad_readback_location"]=="top_level" for r in rows), rows)
        self.assertTrue(all(r["e2e_ttfa_estimate_ms"]>=0 and r["gateway_ttfa_ms"]==90 for r in rows))
        self.assertNotIn("private",json.dumps(rows))
        analysis=bench.analysis_summary(rows)
        groups=[g for g in analysis["groups"] if g["cohort"]=="tts_state"]
        self.assertEqual([(g["config_cache"],g["provider_ws"],g["completed"]) for g in groups],
            [("cold","fresh",1),("cold","reused",1),("warm","fresh",1),("warm","reused",1)])
        self.assertTrue(all(r["performance_analysis"]["asr_mode"]=="streaming" for r in rows if r["profile"]=="api"))
        self.assertTrue(all(r["performance_analysis"]["asr_mode"]=="unknown" for r in rows if r["profile"]=="local"))
        self.assertTrue(all(r["performance_analysis"]["input_association"]=="matched_final_asr" for r in rows))
        self.assertTrue(all(r["performance_analysis"]["response_association"]=="matched_public_input" for r in rows))


    async def test_cli_dry_run_then_explicit_fake_gateway(self):
        from websockets.asyncio.server import serve
        calls = 0
        include_vad = True
        async def handler(ws):
            nonlocal calls
            calls += 1
            key = ws.request.headers.get("Authorization")
            profile = "local" if key == "Bearer od_sk_local-fixture" else "api"
            session = "private-session-"+profile
            first = json.loads(await ws.recv())["session"]
            self.assertNotIn("turn_detection",first["audio"]["input"])
            self.assertNotIn("turn_detection",first)
            if include_vad:
                first["audio"]["input"]["turn_detection"]={"type":"semantic_vad","create_response":True,
                        "candidate_silence_ms":500,"max_silence_ms":1500,"completion_threshold":.5}
            for typ in ("session.created","session.updated"):
                await ws.send(json.dumps({"type":typ,"session":{"id":session,**first}}))
            committed = False
            async for raw in ws:
                e=json.loads(raw)
                if e["type"] == "session.close":
                    await ws.send(json.dumps({"type":"session.closed","session_id":session,"reason":"client_close"}))
                    break
                if e["type"] == "playback.ack":
                    continue
                self.assertEqual(e["type"],"input_audio_buffer.append")
                if not committed:
                    committed = True
                    inp, rid = "private-input-"+profile, "private-response-"+profile
                    await asyncio.sleep(.02)
                    for event in (
                        {"type":"input_audio_buffer.speech_stopped","item_id":inp},
                        {"type":"conversation.item.input_audio_transcription.completed","item_id":inp,"transcript":"private"},
                        {"type":"response.created","response":{"id":rid,"output_modalities":["audio"]}},
                        {"type":"response.output_audio.delta","response_id":rid,"sample_rate_hz":24000,
                         "delta":base64.b64encode(b"\x01\0"*100).decode()},
                        {"type":"response.done","response":{"id":rid,"status":"completed"}},
                        {"type":"console.performance.response","trace":trace(profile,rid,inp,session)}):
                        await ws.send(json.dumps(event))
        with tempfile.TemporaryDirectory() as temp:
            temp=Path(temp)
            path=temp/"fixture.wav"
            with wave.open(str(path),"wb") as wav:
                wav.setparams((1,2,16000,0,"NONE",""))
                wav.writeframes(b"\x01\0"*320)
            async with serve(handler,"127.0.0.1",0) as server:
                url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                cmd=[sys.executable,str(SCRIPT),"--url",url,"--wav",str(path),"--speech-end-sample","320",
                     "--concurrency","1","--repeats","1","--warmup","0","--tail-ms","2000",
                     "--timeout","5","--max-run-seconds","20","--report-dir",str(temp/"report")]
                proc=await asyncio.create_subprocess_exec(*cmd,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
                out,err=await proc.communicate()
                self.assertEqual(proc.returncode,0,err)
                self.assertEqual(json.loads(out)["mode"],"dry_run")
                self.assertEqual(calls,0)
                proc=await asyncio.create_subprocess_exec(*cmd,"--run","--confirm-test-target",
                    env={**os.environ,bench.LOCAL_KEY:"od_sk_local-fixture",bench.API_KEY:"od_sk_api-fixture"},
                    stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
                out,err=await proc.communicate()
                self.assertEqual(proc.returncode,0,(out,err))
                include_vad=False
                unknown=[*cmd[:-1],str(temp/"unknown"),"--profile","api","--run","--confirm-test-target"]
                proc=await asyncio.create_subprocess_exec(*unknown,
                    env={**os.environ,bench.API_KEY:"od_sk_api-fixture"},
                    stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
                uout,uerr=await proc.communicate()
                self.assertEqual(proc.returncode,2,(uout,uerr))
                unknown_report=json.loads((temp/"unknown"/"report.json").read_text())
                self.assertEqual(unknown_report["status"],"partial")
                self.assertEqual(unknown_report["rows"][0]["outcome"],"completed")
                self.assertEqual(unknown_report["rows"][0]["vad_readback"],"NOT_OBSERVED")
                self.assertIsNone(unknown_report["rows"][0]["vad_effective"])
            self.assertEqual(calls,3)
            report=(temp/"report"/"report.json").read_text()
            self.assertNotIn("private",report)
            self.assertNotIn("od_sk_",report)
            self.assertEqual(json.loads(report)["status"],"complete")
            self.assertEqual(len(json.loads(report)["rows"]),2)
            self.assertTrue(all(r["vad_readback_location"]=="audio_input" and r["vad_effective"]["max_silence_ms"]==1500
                                for r in json.loads(report)["rows"]))
            self.assertEqual(json.loads(report)["plan"]["vad_policy"],"application_default_not_overridden")
            self.assertEqual(json.loads(report)["performance_analysis"]["version"],1)
            self.assertTrue((temp/"report"/"analysis.csv").is_file())
            self.assertTrue((temp/"report"/"milestones.csv").is_file())
            self.assertIn("Stage 5 API TTS",out.decode())

    async def test_diagnose_admission_tool_config_no_audio_and_close(self):
        from websockets.asyncio.server import serve
        fixture=bench.Fixture(b"\x01\0"*321+b"\0\0"*320,321,320)
        seen=[]
        async def handler(ws):
            first=json.loads(await ws.recv())["session"]
            await ws.send(json.dumps({"type":"session.created","session":{"id":"secret",**first}}))
            await ws.send(json.dumps({"type":"session.updated","session":{"id":"secret",**first,
                "tools":[{"name":"private_tool_name","parameters":{"anything":"private"}}]}}))
            async for raw in ws:
                e=json.loads(raw); seen.append(e["type"])
                if e["type"]=="session.close":
                    await ws.send(json.dumps({"type":"session.closed","session_id":"secret","reason":"client_close"}))
                    break
        async with serve(handler,"127.0.0.1",0) as server:
            args=SimpleNamespace(url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime",
                                 concurrency=[1], warmup=0, repeats=1, timeout=.2, trace_grace=.1,
                                 max_output_tokens=128,max_output_seconds=30)
            rows=[r for r in bench.make_rows(args) if r["profile"]=="api"]
            fatal=await bench.run_group(args,fixture,"od_sk_test","api",1,rows)
        self.assertTrue(fatal)
        self.assertEqual(seen,["session.close"])
        row=rows[0]
        self.assertEqual(row["admitted_concurrency"],0)
        self.assertEqual(row["reason"],"unexpected_session_tools")
        self.assertEqual(row["admission_diagnostics"]["exposed_tools_count"],1)
        self.assertEqual(row["session_close_status"],"confirmed")
        self.assertNotIn("private",json.dumps(row))

    async def test_conflicting_vad_readback_blocks_before_audio(self):
        from websockets.asyncio.server import serve
        seen=[]
        async def handler(ws):
            body=json.loads(await ws.recv())["session"]
            fast={"type":"semantic_vad","create_response":True,"candidate_silence_ms":300,
                  "max_silence_ms":900,"completion_threshold":.5}
            body["turn_detection"]=fast
            body["audio"]["input"]["turn_detection"]={**fast,"max_silence_ms":1500}
            for typ in ("session.created","session.updated"):
                await ws.send(json.dumps({"type":typ,"session":{"id":"fixture",**body}}))
            async for raw in ws:
                event=json.loads(raw);seen.append(event["type"])
                if event["type"]=="session.close":
                    await ws.send(json.dumps({"type":"session.closed","session_id":"fixture","reason":"client_close"}))
                    return
        async with serve(handler,"127.0.0.1",0) as server:
            args=SimpleNamespace(url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime",
                                 concurrency=[1],warmup=0,repeats=1,timeout=.5,trace_grace=.1,
                                 max_output_tokens=128,max_output_seconds=30)
            rows=[r for r in bench.make_rows(args) if r["profile"]=="api"]
            fixture=bench.Fixture(b"\x01\0"*321+b"\0\0"*320,321,320)
            self.assertTrue(await bench.run_group(args,fixture,"od_sk_test","api",1,rows))
        self.assertEqual(seen,["session.close"])
        self.assertEqual(rows[0]["vad_readback"],"blocked")
        self.assertEqual(rows[0]["vad_readback_reason"],"conflict")
        self.assertEqual(rows[0]["reason"],"vad_contract")
        self.assertEqual(rows[0]["admitted_concurrency"],0)
        self.assertEqual(rows[0]["session_close_status"],"confirmed")

    async def test_turn_based_contract_rejects_native_auto_response_before_audio(self):
        from websockets.asyncio.server import serve
        fixture=bench.Fixture(b"\x01\0"*321+b"\0\0"*320,321,320)
        seen=[]
        async def handler(ws):
            body=json.loads(await ws.recv())["session"]
            self.assertIs(body["extra_body"]["auto_response"], False)
            body["extra_body"]={"auto_response": True}
            for typ in ("session.created","session.updated"):
                await ws.send(json.dumps({"type":typ,"session":{"id":"private-session",**body}}))
            async for raw in ws:
                e=json.loads(raw); seen.append(e["type"])
                if e["type"]=="session.close":
                    await ws.send(json.dumps({"type":"session.closed","session_id":"private-session","reason":"client_close"}))
                    break
        async with serve(handler,"127.0.0.1",0) as server:
            args=SimpleNamespace(url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime",
                                 concurrency=[1],warmup=0,repeats=1,timeout=.5,trace_grace=.1,
                                 max_output_tokens=128,max_output_seconds=30)
            rows=[r for r in bench.make_rows(args) if r["profile"]=="local"]
            self.assertTrue(await bench.run_group(args,fixture,"od_sk_test","local",1,rows))
        self.assertEqual(seen,["session.close"])
        self.assertEqual(rows[0]["admitted_concurrency"],0)
        self.assertEqual(rows[0]["reason"],"session_contract")
        self.assertEqual(rows[0]["session_close_status"],"confirmed")

    async def test_timeout_phases_and_explicit_listen_outcomes(self):
        from websockets.asyncio.server import serve
        fixture=bench.Fixture(b"\x01\0"*321+b"\0\0"*320,321,320)
        cases = (
            ([], "timeout", "await_speech_endpoint"),
            (["stopped"], "timeout", "await_turn_commit"),
            (["stopped","committed"], "timeout", "await_asr_final"),
            (["stopped","committed","final"], "timeout", "await_response_created"),
            (["stopped","committed","final","created"], "timeout", "await_first_audio"),
            (["stopped","committed","final","created","audio"], "timeout", "await_response_done"),
            (["stopped","committed","final","created","judge"], "judge_no_response", "listen_decision"),
            (["stopped","committed","created","empty"], "asr_empty", "listen_decision"),
            (["started","unknown"], "no_response", "listen_decision"),
            (["stopped","committed","unknown"], "no_response", "listen_decision"),
            (["owned_noise"], "no_response", "listen_decision"),
            (["stopped","committed","final","created","wrong_pcm"], "invalid_audio", "await_first_audio"),
            (["stopped","committed","final","created","old_audio"], "legacy_protocol_event", "await_first_audio"),
            (["stopped","committed","final","created","output_text"], "unexpected_output_modality", "await_first_audio"),
        )
        for events,reason,phase in cases:
            with self.subTest(phase=phase, reason=reason):
                async def handler(ws):
                    body=json.loads(await ws.recv())["session"]
                    for typ in ("session.created","session.updated"):
                        await ws.send(json.dumps({"type":typ,"session":{"id":"private-session",**body}}))
                    count=0
                    async for raw in ws:
                        e=json.loads(raw)
                        if e["type"]=="session.close":
                            await ws.send(json.dumps({"type":"session.closed","reason":"client_close","session_id":"private-session"}))
                            break
                        if e["type"]=="playback.ack":
                            continue
                        self.assertEqual(e["type"],"input_audio_buffer.append")
                        count+=len(base64.b64decode(e["audio"]))//2
                        if count!=fixture.frames:
                            continue
                        wire={
                            "started":{"type":"input_audio_buffer.speech_started","audio_start_ms":0,"item_id":"private"},
                            "stopped":{"type":"input_audio_buffer.speech_stopped","item_id":"private"},
                            "committed":{"type":"input_audio_buffer.committed","item_id":"private"},
                            "final":{"type":"conversation.item.input_audio_transcription.completed","item_id":"private","transcript":"private"},
                            "created":{"type":"response.created","response":{"id":"private","output_modalities":["audio"]}},
                            "audio":{"type":"response.output_audio.delta","response_id":"private","delta":"AQABAA=="},
                            "judge":{"type":"response.listen","response":{"id":"private","metadata":{"vllm_omni":{"listen_source":"response_judge"}}}},
                            "empty":{"type":"response.listen","response":{"id":"private","metadata":{"reason":"asr_empty"}}},
                            "unknown":{"type":"response.listen","response":{"status":"listening","metadata":{}}},
                            "owned_noise":{"type":"response.listen","response":{"status":"listening","metadata":{"reason":"silence_or_noise","realtime_item_id":"private"}}},
                            "wrong_pcm":{"type":"response.output_audio.delta","response_id":"private","delta":"AQABAA==","format":"wav"},
                            "old_audio":{"type":"response.audio.delta","response_id":"private","delta":"AQABAA=="},
                            "output_text":{"type":"response.output_text.delta","response_id":"private","delta":"private"},
                        }
                        for k in events:
                            await ws.send(json.dumps(wire[k]))
                async with serve(handler,"127.0.0.1",0) as server:
                    args=SimpleNamespace(url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime",
                                         concurrency=[1],warmup=0,repeats=1,timeout=.15,trace_grace=.1,
                                         max_output_tokens=128,max_output_seconds=30)
                    rows=[r for r in bench.make_rows(args) if r["profile"]=="local"]
                    await bench.run_group(args,fixture,"od_sk_test","local",1,rows)
                row=rows[0]
                self.assertEqual(row["reason"],reason,row)
                self.assertEqual(row["diagnostics"]["phase"],phase,row)
                self.assertTrue(row["diagnostics"]["input_feed_complete"])
                self.assertEqual(row["diagnostics"]["input_samples_sent"],fixture.frames)
                self.assertEqual(row["session_close_status"],"confirmed")
                self.assertIsNone(row["e2e_ttfa_estimate_ms"])
                self.assertNotIn("private",json.dumps(row))

    async def test_unconfirmed_close_stops_following_load_group(self):
        from websockets.asyncio.server import serve
        fixture=bench.Fixture(b"\x01\0"*321+b"\0\0"*320,321,320)
        opened=0
        async def handler(ws):
            nonlocal opened
            opened+=1
            body=json.loads(await ws.recv())["session"]
            for typ in ("session.created","session.updated"):
                await ws.send(json.dumps({"type":typ,"session":{"id":"private-session",**body}}))
            async for raw in ws:
                e=json.loads(raw)
                # Never acknowledge close.
                if e["type"]=="session.close":
                    continue
        async with serve(handler,"127.0.0.1",0) as server:
            args=SimpleNamespace(url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime",
                                 concurrency=[1],warmup=0,repeats=1,timeout=.15,trace_grace=.1,
                                 max_output_tokens=128,max_output_seconds=30)
            rows=bench.make_rows(args)
            stop=await bench.run_matrix(args,fixture,{"local":"od_sk_local","api":"od_sk_api"},rows)
        self.assertEqual(stop,"safety_stop")
        self.assertEqual(opened,1)
        self.assertEqual(rows[0]["session_close_status"],"unconfirmed")
        self.assertEqual(rows[1]["outcome"],"not_run")

    async def test_capacity_rejected_and_no_early_generation_before_updated(self):
        from websockets.asyncio.server import serve
        fixture=bench.Fixture(b"\x01\0"*321+b"\0\0"*320,321,320)
        opened=0
        async def handler(ws):
            nonlocal opened
            opened+=1
            index=opened
            await ws.recv()
            if index==1:
                await ws.send(json.dumps({"type":"error","error":{"code":"capacity_exhausted","message":"PRIVATE"}}))
            else:
                await ws.send(json.dumps({"type":"session.created","session":{"id":"fake"}}))
                # No session.updated => must not send audio, even if created.
                from websockets.exceptions import ConnectionClosed
                try:
                    raw = await asyncio.wait_for(ws.recv(), .25)
                    self.assertEqual(json.loads(raw)["type"],"session.close")
                    await ws.send(json.dumps({"type":"session.closed","session_id":"fake","reason":"client_close"}))
                except (TimeoutError, ConnectionClosed):
                    pass
        async with serve(handler,"127.0.0.1",0) as server:
            args=SimpleNamespace(url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime",
                                 concurrency=[2],warmup=0,repeats=1,timeout=.12, trace_grace=.1,
                                 max_output_tokens=128,max_output_seconds=30)
            rows=[r for r in bench.make_rows(args) if r["profile"]=="local"]
            await bench.run_group(args,fixture,"od_sk_test","local",2,rows)
        self.assertTrue(all(r["outcome"] in ("rejected","failed","not_run") for r in rows))
        self.assertIn("capacity_exhausted",{r["reason"] for r in rows})
        self.assertNotIn("PRIVATE",json.dumps(rows))


if __name__ == "__main__":
    unittest.main()
