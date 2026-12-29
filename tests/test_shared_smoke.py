import asyncio
import base64
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from scripts import shared_smoke as smoke


def state(count=0):
    return dict(identity=["head-1"], models={"asr": ["123"]}, accepted=count, active=0,
                warmup=False, stages=[dict(stage_id=i, attached=1, routable=1, mode="coordinator")
                                      for i in range(5)])


def metrics(api=False):
    rows = {str(i): {"omni_observed_last_ms": 10} for i in range(5)}
    if api:
        rows["2"]["omni_api_request_completed"] = True
    return rows


class SmokeTests(unittest.TestCase):
    def test_evidence(self):
        self.assertFalse(smoke.assess(state(), state(1), metrics(True), True))
        self.assertTrue(smoke.assess(state(), state(1), metrics(), True))
        self.assertTrue(smoke.assess(state(), state(1), metrics(), False))
        rows = metrics()
        rows["1"] = {"omni_observed_submit_ms": 1}
        self.assertTrue(smoke.assess(state(), state(), rows, False))
        after = state()
        after["models"]["asr"] = ["456"]
        self.assertTrue(smoke.assess(state(), after, metrics(), False))
        after = state()
        after["stages"][0]["attached"] = 2
        self.assertFalse(smoke.check_snapshot(after))

    def test_three_turns(self):
        audio = base64.b64encode(b"\x01\x00"*1600).decode()
        keys = ["od_sk_testlocal", "od_sk_testapi"]
        replies = [dict(status="completed", hz=16000, audio=audio, rows=metrics(api))
                   for api in (False, False, True, False)]
        with tempfile.TemporaryDirectory() as directory, patch.object(
                smoke.tempfile, "mkdtemp", return_value=directory), patch.object(
                sys, "argv", ["smoke"]), patch.object(sys, "stdin") as stdin, patch.object(
                smoke.getpass, "getpass", side_effect=keys), patch.object(
                smoke, "snapshot", side_effect=[state(), state(), state(1), state(1)]), patch.object(
                smoke, "request", side_effect=copy.deepcopy(replies)) as send:
            stdin.isatty.return_value = True
            self.assertEqual(smoke.main(), 0)
            calls = [c.args for c in send.call_args_list[1:]]
            self.assertEqual([c[0] for c in calls], keys + keys[:1])
            self.assertEqual(len({c[1] for c in calls}), 1)
            report = (Path(directory) / "report.json").read_text()
            self.assertNotIn("od_sk_", report)
            wavs = {p.name for p in Path(directory).glob("*.wav")}
            self.assertEqual(wavs, {"question.wav", "local_1.wav", "api_1.wav", "local_2.wav"})
            with (Path(directory) / "question.wav").open("rb") as stream:
                self.assertEqual(stream.read(4), b"RIFF")
            evidence = json.loads((Path(directory) / "report.json").read_text())
            self.assertEqual(evidence["input"]["sample_rate_hz"], 16000)
            self.assertEqual(evidence["input"]["channels"], 1)

    def test_voice_protocol(self):
        # Gateway media deltas are deliberately lean. The terminal snapshot
        # alone must satisfy all original Stage and API-route evidence gates.
        for api in (False, True):
            with self.subTest(api=api):
                client = MagicMock()
                ws = client.connect.return_value.__aenter__.return_value
                ws.send = AsyncMock()
                ws.recv = AsyncMock(side_effect=[
                    '{"type":"session.updated"}',
                    '{"type":"response.output_audio_transcript.delta","delta":"fixture"}',
                    '{"type":"response.output_audio.delta","delta":"AQI="}',
                    json.dumps({"type":"response.done","response":{"status":"completed",
                        "metadata":{"vllm_omni":{"omniduplex_request_trace":{"stages":metrics(api)}}}}})])
                with patch.dict(sys.modules, {"websockets.asyncio.client": client}):
                    result = asyncio.run(smoke.turn(dict(source="api" if api else "local", key="test", pcm="AQI=")))
                self.assertEqual(result["rows"], metrics(api))
                self.assertEqual(smoke.assess(state(), state(int(api)), result["rows"], api), [])
                wrong = copy.deepcopy(result["rows"])
                wrong["2"]["omni_api_request_completed"] = not api
                self.assertTrue(smoke.assess(state(), state(int(api)), wrong, api))
                self.assertEqual([json.loads(c.args[0])["type"] for c in ws.send.call_args_list],
                                 ["session.update", "input_audio_buffer.append", "input_audio_buffer.commit",
                                  "response.create"])


    def test_gateway_error_is_returned_with_original_event(self):
        client = MagicMock()
        ws = client.connect.return_value.__aenter__.return_value
        ws.send = AsyncMock()
        gateway_error = {"type": "error", "error": {
            "code": "upstream_unavailable", "message": "head closed before response"}}
        ws.recv = AsyncMock(side_effect=[
            '{"type":"session.updated"}', json.dumps(gateway_error)])
        with patch.dict(sys.modules, {"websockets.asyncio.client": client}):
            result = asyncio.run(smoke.turn(dict(source="local", key="test", pcm="")))
        self.assertEqual(result["status"], "gateway_error")
        self.assertEqual(result["phase"], "response")
        self.assertEqual(result["error"], gateway_error)
        self.assertIn("response.create", result["sent_events"])
        self.assertIn("error", result["received_events"])

    def test_question_generation_failure_writes_report(self):
        keys = ["od_sk_testlocal", "od_sk_testapi"]
        failure = {"status": "gateway_error", "phase": "response",
                   "error": {"type": "error", "error": {
                       "code": "upstream_unavailable", "message": "head transport closed"}},
                   "sent_events": ["session.update", "response.create"],
                   "received_events": ["session.updated", "error"]}
        with tempfile.TemporaryDirectory() as directory, patch.object(
                smoke.tempfile, "mkdtemp", return_value=directory), patch.object(
                sys, "argv", ["smoke"]), patch.object(sys, "stdin") as stdin, patch.object(
                smoke.getpass, "getpass", side_effect=keys), patch.object(
                smoke, "request", return_value=failure):
            stdin.isatty.return_value = True
            self.assertEqual(smoke.main(), 1)
            report = json.loads((Path(directory) / "report.json").read_text())
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["phase"], "question_generation")
            self.assertEqual(report["detail"]["error"]["error"]["code"], "upstream_unavailable")
            self.assertNotIn("od_sk_", (Path(directory) / "report.json").read_text())

    def test_child_process_error_preserves_stderr(self):
        import subprocess
        completed = subprocess.CompletedProcess(args=["docker"], returncode=1,
                                                stdout="", stderr="gateway traceback")
        with patch.object(smoke.subprocess, "run", return_value=completed):
            result = smoke.run("docker", "exec")
        self.assertEqual(result["status"], "child_process_error")
        self.assertIn("gateway traceback", result["error"]["stderr"])

    def test_pair_checks_both_directions_and_overlap(self):
        for cancel, peer in (("api", "local"), ("local", "api")):
            pair = {cancel: dict(status="cancelled", client=dict(first_audio=2, cancel=3, done=4)),
                    peer: dict(status="completed", client=dict(create=1, last_audio=5),
                               rows=metrics(peer == "api"))}
            self.assertFalse(smoke.pair_issues(pair, cancel, state(), state(1)))
            self.assertTrue(smoke.pair_issues(pair, cancel, state(), state(2)))
            pair[peer]["client"]["last_audio"] = 2
            self.assertTrue(smoke.pair_issues(pair, cancel, state(), state(1)))

    def test_pair_protocol(self):
        for cancel in ("local", "api"):
            client = MagicMock()
            sockets = {}
            cancelled = asyncio.Event()

            def connect(url, **kwargs):
                self.assertTrue(url.endswith("/v1/realtime?model=cascade&protocol=od-v2"))
                name = kwargs["additional_headers"]["Authorization"].split()[-1]
                cm = MagicMock()
                ws = sockets[name] = cm.__aenter__.return_value

                async def send(raw):
                    if json.loads(raw)["type"] == "response.cancel":
                        cancelled.set()

                events = iter([{"type": "session.updated"},
                               {"type": "conversation.item.input_audio_transcription.completed"},
                               {"type": "response.output_text.delta", "delta": "ok"},
                               {"type": "response.output_audio.delta", "delta": "AQI="},
                               {"type": "response.done", "response": {
                                   "status": "cancelled" if name == cancel else "completed",
                                   "metadata": {"vllm_omni": {"stage_metrics": metrics(name == "api")}}}}])

                async def recv():
                    event = next(events)
                    if event["type"] == "response.output_audio.delta":
                        if name != cancel:
                            await cancelled.wait()
                        else:
                            await asyncio.sleep(.01)
                    return json.dumps(event)

                ws.send, ws.recv = AsyncMock(side_effect=send), AsyncMock(side_effect=recv)
                return cm

            client.connect.side_effect = connect
            pair = {n: dict(source=n, key=n, pcm="AQI=") for n in ("local", "api")}
            with patch.dict(sys.modules, {"websockets.asyncio.client": client}):
                result = asyncio.run(asyncio.wait_for(smoke.dispatch(dict(pair=pair, cancel=cancel)), 2))
            self.assertFalse(smoke.pair_issues(result, cancel, state(), state(1)))
            for name in pair:
                self.assertEqual(result[name]["sent_events"].count("response.cancel"), int(name == cancel))
                timing = result[name]["client"]
                self.assertGreaterEqual(timing["ttfa_ms"], timing["ttft_ms"])

    def test_shared_text_tool_rounds(self):
        client = MagicMock()
        proofs = {"local": "L123", "api": "A456"}
        submitted = {}

        def connect(url, **kwargs):
            self.assertTrue(url.endswith("/v1/realtime?model=cascade&protocol=od-v2"))
            name = kwargs["additional_headers"]["Authorization"].split()[-1]
            cm = MagicMock()
            ws = cm.__aenter__.return_value
            queue = asyncio.Queue()
            count = 0

            async def send(raw):
                nonlocal count
                event = json.loads(raw)
                kind = event["type"]
                if kind == "session.update":
                    self.assertEqual(event["session"]["output_modalities"], ["text"])
                    queue.put_nowait({"type": "session.updated"})
                if kind == "conversation.item.create" and event["item"]["type"] == "function_call_output":
                    submitted[name] = json.loads(event["item"]["output"])["code"]
                if kind == "response.create":
                    count += 1
                    rid = str(count)
                    queue.put_nowait({"type": "response.created", "response": {"id": rid}})
                    if count == 1:
                        queue.put_nowait({"type": "response.function_call_arguments.done",
                                          "name": "isolation_probe", "call_id": "identical", "response_id": rid})
                    else:
                        queue.put_nowait({"type": "response.output_text.delta", "response_id": rid,
                                          "delta": submitted[name]})
                    queue.put_nowait({"type": "response.done", "response": {
                        "id": rid, "status": "completed",
                        "metadata": {"vllm_omni": {"stage_metrics": metrics(name == "api")}}}})

            async def recv():
                return json.dumps(await queue.get())

            ws.send, ws.recv = send, recv
            return cm

        client.connect.side_effect = connect
        pair = {n: dict(source=n, key=n, pcm="", proof=v) for n, v in proofs.items()}
        with patch.dict(sys.modules, {"websockets.asyncio.client": client}):
            results = asyncio.run(asyncio.wait_for(smoke.dispatch(dict(pair=pair, cancel="tools")), 2))
        self.assertEqual(submitted, proofs)
        self.assertFalse(smoke.tool_issues(results, state(), state(2)))
        self.assertTrue(smoke.tool_issues(results, state(), state(1)))
        results["local"]["rounds"][1] = metrics(True)
        self.assertTrue(smoke.tool_issues(results, state(), state(2)))

    def test_tail_observation(self):
        recv = AsyncMock(side_effect=[{"type": "console.metrics"},
                                      {"type": "response.output_audio.delta", "response_id": "old"}])
        self.assertEqual(asyncio.run(smoke.observe_tail(recv))["response_id"], "old")
        self.assertIsNone(asyncio.run(smoke.observe_tail(asyncio.Queue().get)))

    def test_one_slot_swaps_holder_and_checks_close_code(self):
        for code in (1013, 1000):
            client = MagicMock()
            opened = []

            def connect(url, **kwargs):
                self.assertTrue(url.endswith("/v1/realtime?model=cascade&protocol=od-v2"))
                opened.append(kwargs["additional_headers"]["Authorization"].split()[-1])
                cm = MagicMock()
                ws = cm.__aenter__.return_value
                ws.send = AsyncMock()
                ws.close_code = code
                ws.wait_closed = AsyncMock()
                event = ({"type": "session.updated"} if len(opened) % 2 else
                         {"type": "error", "error": {"code": "capacity_exhausted"}})
                ws.recv = AsyncMock(return_value=json.dumps(event))
                return cm

            client.connect.side_effect = connect
            with patch.dict(sys.modules, {"websockets.asyncio.client": client}), patch.object(
                    asyncio, "sleep", AsyncMock()):
                result = asyncio.run(smoke.dispatch({"single_slot": {"local": "local", "api": "api"}}))
            self.assertEqual(result["status"] == "passed", code == 1013)
            if code == 1013:
                self.assertEqual(opened, ["local", "api", "api", "local", "local"])
                self.assertEqual(result["readmitted"], ["api", "local"])
