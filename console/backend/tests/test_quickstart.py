import json
from pathlib import Path
from threading import Thread

import pytest
from websockets.sync.server import serve

from app.protocol import to_native


@pytest.mark.parametrize("status", ["completed", "failed", "error"])
def test_quickstart(status, monkeypatch, capsys):
    monkeypatch.setenv("OMNIDUPLEX_API_KEY", "demo-only")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")

    def handle(ws):
        assert ws.request.headers["Authorization"] == "Bearer demo-only"
        assert ws.request.path == "/v1/realtime?model=cascade-local"
        assert json.loads(to_native(ws.recv(timeout=3)))["type"] == "session.update"
        if status == "error":
            ws.send(json.dumps({"type": "error"}))
            return
        for kind in ("session.created", "session.updated"):
            ws.send(json.dumps({"type": kind}))
        message = json.loads(to_native(ws.recv(timeout=3)))
        assert message["type"] == "conversation.item.create"
        assert message["item"]["content"][0]["type"] == "input_text"
        assert json.loads(to_native(ws.recv(timeout=3)))["type"] == "response.create"
        for kind in ("response.text.delta", "response.output_text.delta"):
            ws.send(json.dumps({"type": kind, "delta": "OK"}))
        ws.send(json.dumps({"type": "response.done", "response": {"status": status}}))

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
