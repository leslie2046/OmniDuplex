"""Run the real authenticated two-WAV CLI against a local synthetic Gateway."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread
import wave

import pytest
from websockets.sync.server import serve

ROOT=Path(__file__).resolve().parents[3]
SCRIPT=ROOT/"scripts/e2e-smoke.py"


def test_gateway_cli_two_turns(tmp_path):
    observations=[]
    def mock(ws):
        assert ws.request.path=="/v1/realtime?model=minicpm-o&protocol=od-v2"
        assert ws.request.headers["authorization"]=="Bearer od_sk_test-only"
        initial=json.loads(ws.recv())
        assert initial["session"]["model"]=="minicpm-o"
        ws.send(json.dumps({"type":"session.updated","session":initial["session"]}))
        counter=0
        for raw in ws:
            e=json.loads(raw)
            kind=e["type"]
            observations.append(kind)
            if kind=="input_audio_buffer.append" and any(base64.b64decode(e["audio"])):
                counter+=1
                rid="r"+str(counter)
                ws.send(json.dumps({"type":"response.created","response":{"id":rid}}))
                ws.send(json.dumps({"type":"response.output_audio.delta","response_id":rid,"item_id":"i"+str(counter),
                                    "delta":base64.b64encode(bytes(50)).decode(),"sample_rate_hz":24000}))
            elif kind=="playback.ack":
                assert e["played_ms"]==1 and e["committed_ms"]==1
                ws.send(json.dumps({"type":"response.done","response":{"id":e["response_id"],"status":"completed"}}))
            elif kind=="session.close":
                ws.send(json.dumps({"type":"session.closed","reason":"client_closed"}))
                return
    wavs=[]
    for i in (1,2):
        path=tmp_path/(str(i)+".wav")
        with wave.open(str(path),"wb") as f:
            f.setnchannels(1);f.setsampwidth(2);f.setframerate(16000);f.writeframes(bytes([i,0])*1600)
        wavs.append(str(path))
    with serve(mock,"127.0.0.1",0) as server:
        addr=f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime"
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            env={**os.environ,"OD_TEST_RUN":"1","OD_TEST_CONFIRM_TARGET":"1","OD_E2E_TEST_API_KEY":"od_sk_test-only"}
            result=subprocess.run([sys.executable,str(SCRIPT),"--gateway","--url",addr,"--timeout","5",*wavs],
                    env=env,capture_output=True,text=True,timeout=12)
            assert result.returncode==0,result.stdout+result.stderr
            assert "PASS: two native audio responses" in result.stdout
            assert observations.count("playback.ack")==2 and observations[-1]=="session.close"
            without={**env,"OD_TEST_CONFIRM_TARGET":"0"}
            failed=subprocess.run([sys.executable,str(SCRIPT),"--gateway","--url",addr,*wavs],
                    env=without,capture_output=True,text=True,timeout=5)
            assert failed.returncode==1 and "od_sk_" not in failed.stderr
        finally:
            server.shutdown();thread.join(timeout=3)
