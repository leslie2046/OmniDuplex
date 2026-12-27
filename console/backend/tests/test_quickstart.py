import json
from pathlib import Path
from threading import Thread

import pytest
from websockets.sync.server import serve

from app.protocol import to_native
from app.wire_profile import WireProfile


@pytest.mark.parametrize("status", ["completed", "failed", "error"])
def test_quickstart(status, monkeypatch, capsys):
    monkeypatch.setenv("OMNIDUPLEX_API_KEY", "demo-only")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")

    def handle(ws):
        assert ws.request.headers["Authorization"] == "Bearer demo-only"
        assert ws.request.path == "/v1/realtime?model=cascade&protocol=od-v2"
        opening = json.loads(ws.recv(timeout=3))
        assert opening["session"]["type"]=="realtime" and opening["session"]["output_modalities"]==["text"]
        WireProfile().normalize_upload(opening)
        assert json.loads(to_native(json.dumps(opening)))["type"] == "session.update"
        if status == "error":
            ws.send(json.dumps({"type": "error"}))
            return
        for kind in ("session.created", "session.updated"):
            ws.send(json.dumps({"type": kind,"session":{"type":"realtime","output_modalities":["text"]}}))
        message = json.loads(to_native(ws.recv(timeout=3)))
        assert message["type"] == "conversation.item.create"
        assert message["item"]["content"][0]["type"] == "input_text"
        ws.send(json.dumps({"type":"conversation.item.added","item":message["item"]}))
        assert json.loads(to_native(ws.recv(timeout=3)))["type"] == "response.create"
        rid="response-fixture"
        ws.send(json.dumps({"type":"response.created","response":{"id":rid,"output_modalities":["text"]}}))
        for kind in ("response.output_text.delta", "response.output_text.delta"):
            ws.send(json.dumps({"type":kind,"response_id":rid,"delta":"OK"}))
        ws.send(json.dumps({"type":"response.done","response":{"id":rid,"status":status}}))
        if status=="completed":
            assert json.loads(ws.recv(timeout=3))["type"]=="session.close"
            ws.send(json.dumps({"type":"session.closed","reason":"client_close"}))

    path = Path(__file__).parents[2] / "src" / "quickstart.py"
    with serve(handle, "127.0.0.1", 0) as server:
        port = server.socket.getsockname()[1]
        source = path.read_text(encoding="utf-8").replace("localhost:8145", f"127.0.0.1:{port}")
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            if status == "completed":
                exec(source, {})
                assert capsys.readouterr().out == "OKOK\n"
            else:
                with pytest.raises(RuntimeError, match="实时服务|未获得完整"):
                    exec(source, {})
                assert not capsys.readouterr().out
        finally:
            server.shutdown()
            thread.join(timeout=3)
