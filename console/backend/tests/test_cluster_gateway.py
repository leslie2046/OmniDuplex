"""Two independent Gateway apps, PostgreSQL, a real HTTP/WS Head and stub GPU pools."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address
import json
from pathlib import Path
import socket
import threading
import time
import wave
from types import SimpleNamespace
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import create_engine, func, inspect, select, update
from sqlalchemy.orm import Session
import uvicorn

from app import cluster_gateway, cluster_trace, gateway, lifecycle
from app.config import Settings
from app.main import create_app
from app.models import ApiKey, RealtimeSession
from app.protocol import NATIVE_MODEL, NATIVE_TTS_MODEL
from tests import test_access
from tests.test_access import signin, legacy_app
from omniduplex_native import cluster_admission, cluster_config, cluster_http, cluster_registry, local_models
from omniduplex_native.cluster_routes import reference

setup = test_access.setup
KEY = "G" * 48
ADMIN = "A" * 48
native_server = threading.local()


class Pool:
    def _collect_serviceable_replicas(self):
        return [(SimpleNamespace(last_heartbeat=time.time()), 0)]

    def is_replica_available(self, rid):
        return rid == 0


@contextmanager
def head(cfg, patch, mode="cascade", *, shared_device=False, tls=None):
    root = Path(__file__).resolve().parents[3]
    data = cluster_config.read(root / "deploy/native/cluster-example/cluster.json")
    spec = data["pipelines"][mode]
    if shared_device:
        data["nodes"]["b"]["gpus"]["0"] = 1
        data["pipelines"]["minicpm-o"]["workers"]["brain"]["gpus"] = ["0"]
    # Only the speech pool is exhausted by a single Cascade session.
    if mode == "cascade":
        spec["limits"]["llm"] = 2
    stages = range(len(cluster_config.NAMES[mode]))
    m = cluster_registry.Registry(data, mode, uuid4().hex, "profile", {i: str(i) for i in stages}, reader=lambda: data)
    m.pools = [Pool() for _ in stages]
    m.admissions = cluster_admission.Admissions(m)
    for name, row in cluster_config.placements(data, mode).items():
        for sid in row["stages"]:
            m.members[sid, 0] = cluster_registry.Member(name, sid, 0, uuid4().hex, row)
        m.probed.add(name)
    m.fail_open = False
    m.respond = False
    m.sockets = 0
    key = KEY if mode == "cascade" else "N"*48
    patch.setenv("OMNI_CLUSTER_KEY", key)
    patch.setenv("OMNI_CLUSTER_ADMIN_KEY", ADMIN)
    patch.setenv("_OD_CLUSTER_PIPELINE", mode)
    patch.setattr(cluster_http, "registry", lambda: native_server.membership)
    patch.setattr(cluster_admission, "registry", lambda: native_server.membership)
    m.models = {"asr": NATIVE_MODEL, "tts": NATIVE_TTS_MODEL}
    patch.setattr(local_models, "public_models", lambda: m.models.copy())
    app = FastAPI()
    cluster_http.install(app)

    @app.websocket("/v1/realtime")
    async def native(ws: WebSocket):
        assert "authorization" not in ws.headers and "cookie" not in ws.headers
        assert cluster_gateway.PROBE_HEADER not in ws.headers
        m.sockets += 1
        if m.fail_open:
            await ws.close(code=1008)
            return
        session = "duplex-" + uuid4().hex

        async def serve(socket):
            await socket.accept()
            try:
                while True:
                    event = await socket.receive_json()
                    if event["type"] == "session.update":
                        cluster_admission.bind_session(session)
                        m.admissions.reserve(session)
                        event["type"] = "session.updated"
                        for sid in stages:
                            rid = m.admissions.route(session, sid)
                            assert m.admissions.observe(session, sid, rid, "test")
                    elif m.respond:
                        if event["type"] == "session.close":
                            await socket.send_json({"type": "session.closed"})
                            break
                        if not (event["type"] == "response.create" or
                                mode == "minicpm-o" and event["type"] == "input_audio_buffer.append"
                                and any(base64.b64decode(event["audio"]))):
                            continue
                        rid = uuid4().hex
                        for payload in (
                            {"type": "response.created", "response": {"id": rid}},
                            {"type": "response.output_audio.delta", "response_id": rid, "item_id": uuid4().hex,
                             "sample_rate_hz": 24000, "delta": base64.b64encode(b"\1\0" * 480).decode()},
                            {"type": "response.done", "response": {"id": rid, "status": "completed"}},
                        ):
                            await socket.send_json(payload)
                            m.admissions.observe_delivery(session, payload)
                        continue
                    await socket.send_json(event)
            except WebSocketDisconnect:
                pass
            finally:
                m.admissions.release(session)
        await cluster_admission.serve(SimpleNamespace(_omni=None), ws, serve)

    with serving(app, m, tls=tls) as upstream:
        if mode == "cascade":
            cfg.cascade_upstream = upstream
            cfg.cluster_cascade_key = SecretStr(key)
        else:
            cfg.e2e_upstream = upstream
            cfg.cluster_e2e_key = SecretStr(key)
        yield m


@contextmanager
def serving(app, membership=None, *, tls=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        scheme = "wss" if tls else "ws"
        upstream = f"{scheme}://127.0.0.1:{port}/v1/realtime"
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False, lifespan="off",
                                               **(tls or {})))
        def run():
            native_server.membership = membership
            server.run(sockets=[sock])
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            for _ in range(300):
                if server.started:
                    break
                time.sleep(.01)
            assert server.started
            yield upstream
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive()


def credentials(cfg, model, name="first"):
    client = signin(cfg, "owner")
    app = legacy_app(cfg, client, {"model": model, "name": name}).json()
    key = client.post("/api/me/apps/" + app["id"] + "/keys", json={"name": "sdk"}).json()
    return {"authorization": "Bearer " + key["secret"]}


def records(engine, active=True):
    with Session(engine) as db:
        q = select(RealtimeSession)
        if active:
            q = q.where(RealtimeSession.ended_at.is_(None), RealtimeSession.lease_until > func.clock_timestamp())
        return db.scalars(q).all()


@pytest.fixture
def head_tls(tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test-head")])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    (tmp_path / "head.key").write_bytes(key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (tmp_path / "head.crt").write_bytes(cert.public_bytes(pem))
    return {"ssl_certfile": str(tmp_path / "head.crt"), "ssl_keyfile": str(tmp_path / "head.key")}


def test_private_head_trust_is_shared_by_https_and_wss(setup, monkeypatch, head_tls):
    with head(setup, monkeypatch, tls=head_tls) as m:
        target = setup.cascade_upstream
        with pytest.raises(cluster_gateway.Rejected):
            asyncio.run(cluster_gateway.Channel("cascade", target, KEY).sample())
        monkeypatch.setenv("SSL_CERT_FILE", head_tls["ssl_certfile"])
        with pytest.raises(cluster_gateway.Rejected):
            asyncio.run(cluster_gateway.Channel("cascade", target.replace("127.0.0.1", "localhost"), KEY).sample())
        assert not m.sockets and not m.admissions.tickets
        headers = credentials(setup, "cascade")
        with TestClient(create_app(setup)) as client:
            with client.websocket_connect("/v1/realtime", headers=headers) as ws:
                ws.send_json({"type": "session.update", "session": {"model": "cascade"}})
                assert ws.receive_json()["type"] == "session.updated"
                assert len(m.admissions.tickets) == 1
        assert m.sockets == 1 and not m.admissions.tickets


def test_two_gateways_one_speech_slot(setup, monkeypatch):
    engine = create_engine(setup.database_url.get_secret_value())
    monkeypatch.setattr(gateway, "RENEW_SECONDS", .2)
    monkeypatch.setattr(gateway, "CHECK_INTERVAL", .05)
    with head(setup, monkeypatch) as m:
        keys = [credentials(setup, "cascade", f"voice-{i}") for i in range(2)]
        barrier = threading.Barrier(2)
        loser = threading.Event()
        def attempt(client, key):
            barrier.wait(timeout=5)
            with client.websocket_connect("/v1/realtime", headers=key.copy()) as ws:
                ws.send_json({"type": "session.update", "session": {"model": "cascade"}})
                reply = ws.receive_json()
                if reply["type"] == "error":
                    assert reply["error"]["code"] == "capacity_exhausted"
                    with pytest.raises(WebSocketDisconnect) as caught:
                        ws.receive_text()
                    assert caught.value.code == 1013
                    loser.set()
                    return False
                assert reply["type"] == "session.updated"
                assert loser.wait(5)
                row, = records(engine)
                allocation = row.native_allocation
                assert allocation["workers"]["voice"]["replicas"] == {"3": 0, "4": 0}
                assert KEY not in json.dumps(allocation) and "address" not in json.dumps(allocation)
                lease, = m.admissions.status({})["leases"]
                assert lease["ref"] == reference(row.id) and lease["actual"] == {i: 0 for i in range(5)}
                for _ in range(80):
                    current = records(engine)[0]
                    if (current.lease_until > row.lease_until and
                            current.native_allocation.get("actual") == {str(i): 0 for i in range(5)}):
                        break
                    time.sleep(.05)
                else:
                    pytest.fail("Gateway did not renew the shared lease")
                return True
        with TestClient(create_app(setup)) as one, TestClient(create_app(setup)) as two:
            with ThreadPoolExecutor(max_workers=2) as pool:
                attempts = [pool.submit(attempt, client, key) for client, key in zip((one, two), keys)]
                assert sorted(f.result(timeout=15) for f in attempts) == [False, True]
            assert m.sockets == 1 and not records(engine) and not m.admissions.tickets
            with two.websocket_connect("/v1/realtime", headers=keys[1].copy()) as ws:
                ws.send_json({"type": "session.update", "session": {"model": "cascade"}})
                assert ws.receive_json()["type"] == "session.updated"
            assert len(records(engine, active=False)) == 2 and not records(engine)
            with Session(engine) as db:
                assert not cluster_trace.lookup(db, setup)
                rows = cluster_trace.lookup(db, setup, node="b", include_ended=True)
                assert len(rows) == 2
                assert all(row["end_reason"] for row in rows)
                assert all(row["actual"] == {str(i): 0 for i in range(5)} for row in rows)
                assert cluster_trace.lookup(db, setup, ref=rows[0]["ref"], include_ended=True) == rows[:1]
                assert not cluster_trace.lookup(db, setup, node="other", include_ended=True)
                assert KEY not in json.dumps(rows) and "od_sk_" not in json.dumps(rows)
    engine.dispose()


def test_two_heads_share_one_physical_budget_without_sharing_sessions(setup, monkeypatch):
    engine = create_engine(setup.database_url.get_secret_value())
    with head(setup, monkeypatch, shared_device=True) as cascade, \
            head(setup, monkeypatch, "minicpm-o", shared_device=True) as mini:
        local = credentials(setup, "cascade", "standard")
        voice = credentials(setup, "minicpm-o", "end-to-end")
        with TestClient(create_app(setup)) as one, TestClient(create_app(setup)) as two:
            with one.websocket_connect("/v1/realtime", headers=local.copy()) as ws:
                ws.send_json({"type": "session.update", "session": {"model": "cascade"}})
                assert ws.receive_json()["type"] == "session.updated"
                with two.websocket_connect("/v1/realtime", headers=voice.copy()) as blocked:
                    blocked.send_json({"type": "session.update", "session": {"model": "minicpm-o"}})
                    assert blocked.receive_json()["error"]["code"] == "capacity_exhausted"
                    with pytest.raises(WebSocketDisconnect) as caught:
                        blocked.receive_text()
                    assert caught.value.code == 1013
                assert len(cascade.admissions.tickets) == 1 and not mini.admissions.tickets
                assert len(records(engine)) == 1
            cascade.admissions.control("drain", "all", {})
            with two.websocket_connect("/v1/realtime", headers=voice.copy()) as ws:
                ws.send_json({"type": "session.update", "session": {"model": "minicpm-o"}})
                assert ws.receive_json()["type"] == "session.updated"
                assert not cascade.admissions.tickets and len(mini.admissions.tickets) == 1
                row, = records(engine)
                assert row.native_allocation["generation"] == mini.generation != cascade.generation
                assert set(row.native_allocation["workers"]) == {"brain", "voice"}
            assert not records(engine)
    engine.dispose()


def test_browser_ticket_survives_incompatible_model_but_is_single_use(setup, monkeypatch):
    engine = create_engine(setup.database_url.get_secret_value())
    with head(setup, monkeypatch) as m, TestClient(create_app(setup)) as proxy:
        user = signin(setup, "owner")
        app = legacy_app(setup, user, {"model": "cascade", "name": "browser"}).json()
        assert user.post("/v1/realtime/tickets", json={"app_id": app["id"]}).is_success
        headers = {"origin": setup.origin, "cookie": "; ".join(f"{k}={v}" for k, v in user.cookies.items())}
        for mismatch in ("asr", "tts"):
            with monkeypatch.context() as ctx:
                ctx.setitem(m.models, mismatch, "other-model")
                with proxy.websocket_connect("/v1/realtime", headers=headers.copy()) as ws:
                    ws.send_json({"type": "session.update", "session": {"model": "cascade"}})
                    assert ws.receive_json()["error"]["code"] == "no_healthy_instance"
            assert not m.sockets and not records(engine, active=False)
        with proxy.websocket_connect("/v1/realtime", headers=headers.copy()) as ws:
            ws.send_json({"type": "session.update", "session": {"model": "cascade"}})
            assert ws.receive_json()["type"] == "session.updated"
        with pytest.raises(WebSocketDisconnect) as closed:
            with proxy.websocket_connect("/v1/realtime", headers=headers.copy()):
                pytest.fail("Browser ticket reused")
        assert closed.value.code == 1008 and m.sockets == 1
    engine.dispose()


def test_revocation_between_offer_and_reservation_prevents_admission(setup, monkeypatch):
    engine = create_engine(setup.database_url.get_secret_value())
    with head(setup, monkeypatch) as m, TestClient(create_app(setup)) as proxy:
        key = credentials(setup, "cascade")
        sample = cluster_gateway.Channel.sample

        async def revoke(channel):
            await sample(channel)
            with engine.begin() as db:
                # Never hold the global admission lock over an outbound RPC.
                assert db.scalar(select(func.pg_try_advisory_xact_lock(704332109)))
                db.execute(update(ApiKey).values(enabled=False))

        monkeypatch.setattr(cluster_gateway.Channel, "sample", revoke)
        with pytest.raises(WebSocketDisconnect) as closed:
            with proxy.websocket_connect("/v1/realtime", headers=key):
                pytest.fail("Revoked access admitted")
        assert closed.value.code == 1008 and not m.sockets and not records(engine, active=False)
    engine.dispose()


def test_downgrade_refuses_active_native_leases_then_preserves_session(setup, monkeypatch):
    for name, value in {"OD_DATABASE_URL": setup.database_url.get_secret_value(), "OD_ORIGIN": setup.origin,
                        "OD_OIDC_ISSUER": "https://issuer.example.test", "OD_OIDC_CLIENT_ID": "fixture",
                        "OD_OIDC_CLIENT_SECRET": "fixture"}.items():
        monkeypatch.setenv(name, value)
    engine = create_engine(setup.database_url.get_secret_value())
    config = Config("alembic.ini")
    command.stamp(config, "0055")
    with head(setup, monkeypatch), TestClient(create_app(setup)) as proxy:
        key = credentials(setup, "cascade")
        with proxy.websocket_connect("/v1/realtime", headers=key) as ws:
            ws.send_json({"type": "session.update", "session": {"model": "cascade"}})
            assert ws.receive_json()["type"] == "session.updated"
            row, = records(engine)
            with pytest.raises(RuntimeError, match="Drain active native leases"):
                command.downgrade(config, "0054")
            assert records(engine)[0].native_allocation == row.native_allocation
    command.downgrade(config, "0054")
    assert "native_allocation" not in {column["name"] for column in inspect(engine).get_columns("realtime_sessions")}
    command.upgrade(config, "0055")
    recovered, = records(engine, active=False)
    assert recovered.id == row.id and recovered.native_allocation is None
    assert "ix_native_active_lease" in {index["name"] for index in inspect(engine).get_indexes("realtime_sessions")}
    engine.dispose()


@pytest.mark.parametrize("mode", ["cascade", "minicpm-o"])
def test_handshake_rollback_expired_lease_and_duplicate_close(setup, monkeypatch, mode):
    engine = create_engine(setup.database_url.get_secret_value())
    with head(setup, monkeypatch, mode) as m:
        key = credentials(setup, mode)
        with TestClient(create_app(setup)) as client:
            m.fail_open = True
            with client.websocket_connect("/v1/realtime", headers=key.copy()) as ws:
                with pytest.raises(WebSocketDisconnect) as error:
                    ws.receive_text()
                assert error.value.code == 1011
            assert not records(engine) and not m.admissions.tickets
            m.fail_open = False
            with client.websocket_connect("/v1/realtime", headers=key.copy()) as ws:
                ws.send_json({"type": "session.update", "session": {"model": mode}})
                assert ws.receive_json()["type"] == "session.updated"
                row, = records(engine)
                assert row.native_allocation["pipeline"] == mode
                with engine.begin() as db:
                    db.execute(update(RealtimeSession).where(RealtimeSession.id == row.id).values(
                        lease_until=func.clock_timestamp()-timedelta(seconds=1)))
                assert not lifecycle.renew(engine, row)
                assert lifecycle.maintenance(engine, setup)[0] == 1
            gateway.finish(engine, row, "duplicate")
            assert not records(engine) and not m.admissions.tickets
            with Session(engine) as db:
                assert db.get(RealtimeSession, row.id).end_reason == "lease_expired"
    engine.dispose()


def test_admin_and_probe_auth_are_separate(setup, monkeypatch):
    with head(setup, monkeypatch) as m:
        admin = cluster_gateway.Channel("cascade", setup.cascade_upstream, ADMIN)
        read = cluster_gateway.Channel("cascade", setup.cascade_upstream, KEY)
        with pytest.raises(cluster_gateway.Rejected):
            asyncio.run(read.command("drain", slot="all"))
        with pytest.raises(cluster_gateway.Rejected):
            asyncio.run(admin.sample())
        snapshot = asyncio.run(admin.command("status"))
        assert "address" not in json.dumps(snapshot) and KEY not in json.dumps(snapshot)
        key = credentials(setup, "cascade")
        with TestClient(create_app(setup)) as client:
            for headers in ({**key, cluster_gateway.PROBE_HEADER: "f"*64}, key):
                if headers == key:
                    m.admissions.control("drain", "all", {})
                with client.websocket_connect("/v1/realtime", headers=headers.copy()) as ws:
                    assert ws.receive_json()["type"] == "error"
            assert not m.sockets


def test_prepare_reply_lost_rolls_back_both_sides(setup, monkeypatch):
    engine = create_engine(setup.database_url.get_secret_value())
    with head(setup, monkeypatch) as m:
        key = credentials(setup, "cascade")
        original = cluster_gateway.Channel.command
        async def lose_confirmation(channel, op, **fields):
            reply = await original(channel, op, **fields)
            if op == "prepare":
                assert len(m.admissions.tickets) == 1 and len(records(engine)) == 1
                raise cluster_gateway.Rejected()
            return reply
        with TestClient(create_app(setup)) as client:
            with monkeypatch.context() as ctx:
                ctx.setattr(cluster_gateway.Channel, "command", lose_confirmation)
                with client.websocket_connect("/v1/realtime", headers=key.copy()) as ws:
                    assert ws.receive_json()["type"] == "error"
                    with pytest.raises(WebSocketDisconnect) as caught:
                        ws.receive_text()
                    assert caught.value.code == 1013
            assert not records(engine) and not m.admissions.tickets and m.sockets == 0
            with client.websocket_connect("/v1/realtime", headers=key.copy()) as ws:
                ws.send_json({"type": "session.update", "session": {"model": "cascade"}})
                assert ws.receive_json()["type"] == "session.updated"
    engine.dispose()


@pytest.mark.parametrize("mode", ["cascade", "minicpm-o"])
def test_two_round_launcher_probe_over_gateway(setup, monkeypatch, tmp_path, mode):
    """Run the actual operator client over two loopback WS connections, no real models."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    import cluster_probe
    import realtime_test_config
    monkeypatch.setattr(realtime_test_config, "ROOT", tmp_path)
    audio = str(tmp_path / "fixture.wav")
    with wave.open(audio, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(b"\1\0" * 1600)
    with head(setup, monkeypatch, mode) as m:
        key = credentials(setup, mode)
        m.probed.clear()
        m.respond = True
        admin = cluster_gateway.Channel(mode, setup.upstream_for(mode), ADMIN)
        codes = []

        def command(service, op, slot):
            assert service == "head"
            result = asyncio.run(admin.command(op, slot=slot))
            if op == "probe":
                codes.append(result["probe"])
            return result

        with serving(create_app(setup)) as target:
            monkeypatch.setenv("OD_TEST_ENDPOINT", target)
            monkeypatch.setenv("OD_TEST_RUN", "1")
            monkeypatch.setenv("OD_TEST_CONFIRM_TARGET", "1")
            monkeypatch.setenv("OD_PERF_LOCAL_KEY" if mode == "cascade" else realtime_test_config.E2E_KEY,
                               key["authorization"].split()[1])
            project = SimpleNamespace(mode=mode, execute=command)
            result = cluster_probe.run(project, "all", [audio, audio])
            assert set(result["ready"]) == set(m.spec["workers"])
            assert len(codes) == 1 and m.sockets == 1 and not m.admissions.tickets
            with TestClient(create_app(setup)) as client:
                with client.websocket_connect("/v1/realtime",
                        headers={**key, cluster_gateway.PROBE_HEADER: codes[0]}) as ws:
                    assert ws.receive_json()["type"] == "error"
            assert m.sockets == 1


def test_cluster_settings_reject_key_reuse_pools_and_cleartext(setup):
    args = setup.model_dump()
    args.update(cluster_cascade_key=KEY, cluster_e2e_key=KEY,
                cascade_upstream="wss://cascade/v1/realtime", e2e_upstream="wss://e2e/v1/realtime")
    with pytest.raises(ValueError, match="independent"):
        Settings(_env_file=None, **args)
    args["cluster_e2e_key"] = "x"*32
    Settings(_env_file=None, **args)
    args["e2e_upstream"] = "ws://private/v1/realtime"
    with pytest.raises(ValueError, match="TLS"):
        Settings(_env_file=None, **args)
