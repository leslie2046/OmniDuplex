"""Opt-in Linux check. Run from console/backend with pytest tests/cluster_nginx.py.

Exercise the private proxy configuration with two actual TLS listeners, two
Gateway instances and the PostgreSQL test database. Only model execution and
GPU membership are simulated. No production Nginx config or process is used.
"""
from contextlib import ExitStack, contextmanager
from pathlib import Path
import socket
import subprocess
import time
from urllib.parse import urlsplit

from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine

from app import lifecycle
from app.main import create_app
from tests import test_cluster_gateway as fixture

setup = fixture.setup
head_tls = fixture.head_tls


@contextmanager
def proxy(folder, upstream, tls):
    folder.mkdir()
    include = Path(__file__).resolve().parents[3] / "deploy/native/nginx-cluster.conf"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = folder / "nginx.conf"
    config.write_text(f"""
        daemon off;
        master_process off;
        pid nginx.pid;
        error_log stderr warn;
        events {{}}
        http {{
            access_log off;
            client_body_temp_path body;
            proxy_temp_path proxy;
            server {{
                listen 127.0.0.1:{port} ssl;
                ssl_certificate "{tls['ssl_certfile']}";
                ssl_certificate_key "{tls['ssl_keyfile']}";
                allow 127.0.0.1;
                deny all;
                set $od_head_port {urlsplit(upstream).port};
                include "{include}";
            }}
        }}
    """)
    with subprocess.Popen(["nginx", "-p", str(folder), "-c", str(config), "-e", "stderr"]) as process:
        try:
            for _ in range(100):
                assert process.poll() is None
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=.2):
                        break
                except OSError:
                    time.sleep(.03)
            else:
                pytest.fail("Local Nginx did not start")
            yield f"wss://127.0.0.1:{port}/v1/realtime"
        finally:
            process.terminate()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()


def test_both_pipelines_outlive_initial_lease(setup, monkeypatch, tmp_path, head_tls):
    engine = create_engine(setup.database_url.get_secret_value())
    modes = ("cascade", "minicpm-o")
    monkeypatch.setenv("SSL_CERT_FILE", head_tls["ssl_certfile"])
    with ExitStack() as stack:
        stack.callback(engine.dispose)
        heads = {mode: stack.enter_context(fixture.head(setup, monkeypatch, mode)) for mode in modes}
        for mode, attr in zip(modes, ("cascade_upstream", "e2e_upstream")):
            target = stack.enter_context(proxy(tmp_path / mode, getattr(setup, attr), head_tls))
            setattr(setup, attr, target)
        keys = {mode: fixture.credentials(setup, mode, mode) for mode in modes}
        gateways = [stack.enter_context(TestClient(create_app(setup))) for _ in modes]

        def connect(gateway, mode):
            return gateway.websocket_connect("/v1/realtime", headers=keys[mode].copy())

        def confirm(ws, mode):
            ws.send_json({"type": "session.update", "session": {"model": mode}})
            assert ws.receive_json()["type"] == "session.updated"

        with ExitStack() as sessions:
            for mode, gateway in zip(modes, gateways):
                confirm(sessions.enter_context(connect(gateway, mode)), mode)
            initial = {row.model: row for row in fixture.records(engine)}
            assert set(initial) == set(modes)
            time.sleep(lifecycle.LEASE_SECONDS + lifecycle.RENEW_SECONDS)
            current = fixture.records(engine)
            assert len(current) == 2
            for row in current:
                first = initial[row.model]
                assert row.id == first.id and row.lease_until > first.lease_until
                assert row.native_allocation["workers"] == first.native_allocation["workers"]
                lease, = heads[row.model].admissions.status({})["leases"]
                assert lease["state"] == "bound"
            for mode, gateway in zip(modes, reversed(gateways)):
                with connect(gateway, mode) as blocked:
                    assert blocked.receive_json()["error"]["code"] == "capacity_exhausted"
                    with pytest.raises(WebSocketDisconnect) as closed:
                        blocked.receive_text()
                    assert closed.value.code == 1013
        assert not fixture.records(engine) and not any(m.admissions.tickets for m in heads.values())
        for mode, gateway in zip(modes, reversed(gateways)):
            with connect(gateway, mode) as ws:
                confirm(ws, mode)
        assert len(fixture.records(engine, active=False)) == 4 and not fixture.records(engine)
