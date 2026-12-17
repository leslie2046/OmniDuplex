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
        replies = [dict(hz=16000, audio=audio, rows=metrics(api))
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
            self.assertEqual([c[1] for c in calls], keys + keys[:1])
            self.assertEqual(len({c[2] for c in calls}), 1)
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
        client = MagicMock()
        ws = client.connect.return_value.__aenter__.return_value
        ws.send = AsyncMock()
        ws.recv = AsyncMock(side_effect=[
            '{"type":"session.created"}',
            '{"type":"response.output_audio.delta","delta":"AQI="}',
            json.dumps({"type": "response.done", "response": {"status": "completed",
                        "metadata": {"vllm_omni": {"omniduplex_request_trace": {"stages": metrics(True)}}}}})])
        with patch.dict(sys.modules, {"websockets.asyncio.client": client}):
            result = asyncio.run(smoke.turn(dict(model="cascade-api", key="test", pcm="AQI=")))
        self.assertEqual(result["rows"], metrics(True))
        self.assertEqual([json.loads(c.args[0])["type"] for c in ws.send.call_args_list],
                         ["session.update", "input_audio_buffer.append", "input_audio_buffer.commit",
                          "response.create"])
