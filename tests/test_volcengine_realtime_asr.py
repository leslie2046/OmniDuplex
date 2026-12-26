"""Protocol and private worker lifecycle, without contacting provider."""
import asyncio
import base64
import json
import struct

import unittest
import tempfile
from pathlib import Path
from websockets.asyncio.server import serve

from omniduplex_native.api_asr import ASRConfig, ApiASRError, ApiASRProtocolError
from omniduplex_native.api_asr_worker import RemoteASRStream, ManagedASRRequestFailure, create_app
from omniduplex_native.volcengine_asr import (
    MODEL, ROOT, ENDPOINT, COMPLETED, PARTIAL, SUBCOMMIT, Segments, encode_pcm, stream,
)

CONFIG = ASRConfig("volcengine", ROOT, MODEL, "mock-key", {"delay": "low", "enable_itn": False})
ROUTE = {"route": "oda_" + "a" * 60, "connection_ref": "asr:test", "model_id": MODEL,
         "parameters": CONFIG.parameters}
FRAME = struct.pack("<320f", *([0.5] * 320))


def event(kind, item=None, text=None, **extras):
    result = {"type": kind, **extras}
    if item is not None:
        result["item_id"] = item
    if kind in (COMPLETED, PARTIAL):
        result["content_index"] = 0
        result["transcript" if kind == COMPLETED else "partial_transcript"] = text
    return json.dumps(result)


def check_segment_chain_revisions_and_gaps():
    s = Segments()
    for raw in (event(PARTIAL, "p1", "天汽"), event(PARTIAL, "p1", "天气"),
                event("input_audio_buffer.committed", "p1", previous_item_id=None),
                event(COMPLETED, "p1", "天气"),
                event(PARTIAL, "p2", "南京")):
        s.ingest(json.loads(raw))
    assert s.snapshot() == "天气南京"
    with unittest.TestCase().assertRaises(ApiASRProtocolError):
        s.finish()
    s.ingest(json.loads(event("input_audio_buffer.committed", "p2", previous_item_id="p1")))
    s.ingest(json.loads(event(COMPLETED, "p2", "南京")))
    assert s.finish() == "天气南京"
    assert len(base64.b64decode(encode_pcm(FRAME))) == 640


def check_realtime_stream_sends_before_commit_and_flushes_short_tail():
    asyncio.run(_test_realtime_stream_sends_before_commit_and_flushes_short_tail())


async def _test_realtime_stream_sends_before_commit_and_flushes_short_tail():
    gate = asyncio.Event()
    snapshots = []
    sent = []

    async def upstream(ws):
        creation = json.loads(await ws.recv())
        assert creation["type"] == "session.create"
        inp = creation["session"]["audio"]["input"]
        assert inp["transcription"] == {"model": MODEL, "delay": "low"}
        assert inp["turn_detection"] is None
        assert creation["extension"]["request"]["enable_itn"] is False
        await ws.send(event("session.created", session={"id": "s"}))
        first = json.loads(await ws.recv())
        assert first["type"] == "input_audio_buffer.append"
        assert len(base64.b64decode(first["audio"])) == 640
        await ws.send(event(PARTIAL, "a", "天汽"))
        await ws.send(event(PARTIAL, "a", "天气"))
        await ws.send(event("input_audio_buffer.committed", "a", previous_item_id=None))
        await ws.send(event(COMPLETED, "a", "天气"))
        second = json.loads(await ws.recv())
        sent.append(second["type"])
        await ws.send(event(PARTIAL, "b", "南京"))
        close = json.loads(await ws.recv())
        assert close["type"] == "session.close"
        sent.append(close["type"])
        await ws.send(event("input_audio_buffer.committed", "b", previous_item_id="a"))
        await ws.send(event(COMPLETED, "b", "南京"))
        await ws.send(event("session.closed"))

    async def partial(text):
        snapshots.append(text)
        if text == "天气":
            gate.set()

    async def frames():
        yield FRAME
        await asyncio.wait_for(gate.wait(), timeout=2)
        yield FRAME[:80]

    async with serve(upstream, "127.0.0.1", 0) as server:
        from websockets.asyncio.client import connect
        port = server.sockets[0].getsockname()[1]
        def connector(uri, **kw):
            assert uri == ENDPOINT and kw["additional_headers"] == {"X-Api-Key": "mock-key"}
            return connect(f"ws://127.0.0.1:{port}", **kw)
        assert await stream(CONFIG, frames(), partial, connector=connector) == "天气南京"
    assert snapshots == ["天汽", "天气", "天气南京"]
    assert sent == ["input_audio_buffer.append", "session.close"]


def check_premature_terminal_is_failure():
    asyncio.run(_test_premature_terminal_is_failure())


async def _test_premature_terminal_is_failure():
    async def upstream(ws):
        await ws.recv()
        await ws.send(event("session.created", session={"id": "s"}))
        await ws.recv()
        await ws.send(event("session.closed"))

    async def frames():
        yield FRAME
        await asyncio.sleep(2)

    async def partial(_):
        pass
    async with serve(upstream, "127.0.0.1", 0) as server:
        from websockets.asyncio.client import connect
        port = server.sockets[0].getsockname()[1]
        def connector(uri, **kw):
            return connect(f"ws://127.0.0.1:{port}", **kw)
        with unittest.TestCase().assertRaises(ApiASRError):
            await stream(CONFIG, frames(), partial, connector=connector)


def check_private_worker_unix_partial_and_final(tmp_path):
    asyncio.run(_test_private_worker_unix_partial_and_final(tmp_path))


async def _test_private_worker_unix_partial_and_final(tmp_path):
    import uvicorn
    import socket
    path = str(tmp_path / "asr.sock")
    ready = asyncio.Event()
    seen = []

    class Resolver:
        async def select(self, route):
            assert route == ROUTE
            return CONFIG

    async def fake(config, frames, on_partial):
        async for pcm in frames:
            assert pcm == FRAME
            await on_partial("天气")
        return "天气"

    app = create_app(Resolver(), provider_stream=fake, max_concurrent=1)
    connector = None
    try:
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.close()
        config = uvicorn.Config(app, uds=path, log_level="critical", lifespan="off", access_log=False)
    except PermissionError:
        # Some hosted test environments forbid AF_UNIX; exercise the exact
        # same WebSocket app and stream client over an ephemeral loopback socket.
        config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="critical",
                                lifespan="off", access_log=False)
        from websockets.asyncio.client import connect
        def connector(path, uri, **kw):
            port = server.servers[0].sockets[0].getsockname()[1]
            return connect(f"ws://127.0.0.1:{port}/stream", **kw)
    server = uvicorn.Server(config)
    service = asyncio.create_task(server.serve())
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(.01)
        assert server.started
        def partial(text):
            seen.append(text)
            ready.set()
        task = RemoteASRStream(ROUTE, partial, socket_path=path, connector=connector)
        # Arbitrary native append boundaries must reassemble one 20ms packet.
        task.append(FRAME[:640])
        task.append(FRAME[640:])
        await asyncio.wait_for(ready.wait(), 2)
        assert seen == ["天气"]
        assert await asyncio.wait_for(task.finish(), 2) == "天气"
        task2 = RemoteASRStream(ROUTE, partial, socket_path=path, connector=connector)
        task2.append(FRAME)
        task2.cancel()
        with unittest.TestCase().assertRaises(ManagedASRRequestFailure):
            await task2.finish()
    finally:
        server.should_exit = True
        await service

async def short_tail_flush():
    final_barrier = asyncio.Event()
    seen = []
    async def upstream(ws):
        await ws.recv()
        await ws.send(event("session.created", session={"id": "short"}))
        total = 0
        while True:
            message = json.loads(await ws.recv())
            if message["type"] == "session.close":
                assert total == 240 * 16 * 2  # exactly 240ms provider PCM16
                break
            assert message["type"] == "input_audio_buffer.append"
            total += len(base64.b64decode(message["audio"]))
        await ws.send(event("input_audio_buffer.committed", "short", previous_item_id=None))
        await ws.send(event("conversation.item.done", item={"id": "short"}))
        final_barrier.set()
        await asyncio.sleep(.05)
        await ws.send(event(COMPLETED, "short", "您好"))
        await ws.send(event("session.closed"))

    async def frames():
        for _ in range(12):
            yield FRAME

    async def partial(text):
        seen.append(text)

    async with serve(upstream, "127.0.0.1", 0) as server:
        from websockets.asyncio.client import connect
        port = server.sockets[0].getsockname()[1]
        task = asyncio.create_task(stream(CONFIG, frames(), partial,
            connector=lambda _uri, **kw: connect(f"ws://127.0.0.1:{port}", **kw)))
        await asyncio.wait_for(final_barrier.wait(), 2)
        assert not task.done(), "item.done must not mean recognized"
        assert await asyncio.wait_for(task, 2) == "您好"
    assert seen[-1] == "您好"


async def missing_segment_rejected():
    async def upstream(ws):
        await ws.recv()
        await ws.send(event("session.created", session={"id": "missing"}))
        await ws.recv()  # PCM
        await ws.recv()  # close
        await ws.send(event("input_audio_buffer.committed", "p1", previous_item_id=None))
        await ws.send(event(COMPLETED, "p1", "天气"))
        await ws.send(event("input_audio_buffer.committed", "p2", previous_item_id="p1"))
        await ws.send(event("conversation.item.done", item={"id":"p2"}))
        await ws.send(event("session.closed"))

    async def frames():
        yield FRAME
    async def partial(_text):
        pass
    async with serve(upstream, "127.0.0.1", 0) as server:
        from websockets.asyncio.client import connect
        port = server.sockets[0].getsockname()[1]
        with unittest.TestCase().assertRaises(ApiASRProtocolError):
            await stream(CONFIG, frames(), partial,
                         connector=lambda _uri, **kw: connect(f"ws://127.0.0.1:{port}", **kw))



async def auto_segment_races_hint(code):
    snapshots = []
    async def upstream(ws):
        await ws.recv()
        await ws.send(event("session.created", session={"id":"long"}))
        received_bytes = 0
        while True:
            message = json.loads(await ws.recv())
            kind = message["type"]
            if kind == "input_audio_buffer.commit":
                assert received_bytes == 50 * 16000 * 2
                # Vendor auto-committed precisely before the internal hint.
                await ws.send(event("input_audio_buffer.committed", "old", previous_item_id=None))
                await ws.send(event(COMPLETED, "old", "第一段"))
                await ws.send(event("error", error={"type":"invalid_request_error",
                    "code":code, "event_id":message["event_id"]}))
                continue
            if kind == "session.close":
                assert received_bytes == (50 * 16000 + 320) * 2
                await ws.send(event("input_audio_buffer.committed", "tail", previous_item_id="old"))
                await ws.send(event(COMPLETED, "tail", "短尾"))
                await ws.send(event("session.closed"))
                break
            assert kind == "input_audio_buffer.append"
            received_bytes += len(base64.b64decode(message["audio"]))

    async def frames():
        # Simulate the decoded length at the documented auto-split boundary.
        for _ in range(2500):
            yield FRAME
        yield SUBCOMMIT
        yield FRAME

    async def partial(text):
        snapshots.append(text)
    async with serve(upstream, "127.0.0.1", 0) as server:
        from websockets.asyncio.client import connect
        port = server.sockets[0].getsockname()[1]
        final = await stream(CONFIG, frames(), partial,
            connector=lambda _uri, **kw: connect(f"ws://127.0.0.1:{port}", **kw))
    assert final == "第一段短尾"
    assert snapshots == ["第一段","第一段短尾"]


async def empty_audio_terminal_is_normal():
    async def upstream(ws):
        await ws.recv()
        await ws.send(event("session.created", session={"id":"empty"}))
        await ws.recv()
        assert json.loads(await ws.recv())["type"] == "session.close"
        await ws.send(event("session.failed", error={"type":"invalid_request_error","code":"empty_audio"}))
    async def frames():
        yield FRAME
    async def partial(_):
        raise AssertionError("empty input must not emit text")
    async with serve(upstream, "127.0.0.1", 0) as server:
        from websockets.asyncio.client import connect
        port = server.sockets[0].getsockname()[1]
        assert await stream(CONFIG, frames(), partial,
            connector=lambda _uri, **kw: connect(f"ws://127.0.0.1:{port}", **kw)) == ""


async def rejected_handshake(logs):
    from websockets.asyncio.client import connect
    from websockets.http11 import Response
    from websockets.datastructures import Headers
    async def reject(_connection, _request):
        return Response(401,"Unauthorized",Headers([("Content-Length","16")]),b"SECRET-ERRORBODY")
    async def upstream(_ws):
        raise AssertionError("rejected handshake must not upload")
    async def frames():
        raise AssertionError("audio must never be requested before authorization")
        yield FRAME
    async def partial(_):
        raise AssertionError("partial must not be emitted")
    async with serve(upstream, "127.0.0.1", 0, process_request=reject) as server:
        port = server.sockets[0].getsockname()[1]
        with unittest.TestCase().assertRaises(ApiASRError):
            await stream(CONFIG, frames(), partial,
                connector=lambda _uri, **kw: connect(f"ws://127.0.0.1:{port}", **kw))
    joined = "\n".join(logs.output)
    assert "phase=handshake kind=http_rejected http_status=401" in joined, joined
    assert "ws_connected_ms=None" in joined
    assert "SECRET-ERRORBODY" not in joined
    assert "mock-key" not in joined


async def rejected_session_create(logs, unsafe=False):
    config = ASRConfig("volcengine",ROOT,MODEL,"mock-key",{})
    async def upstream(ws):
        request = json.loads(await ws.recv())
        assert request["session"]["audio"]["input"]["transcription"] == {"model":MODEL,"delay":"high"}
        assert request["session"]["audio"]["input"]["turn_detection"] is None
        assert "extension" not in request  # exact official minimal default request
        await ws.send(event("session.failed", error={
            "type":"invalid_request_error",
            "code":"SECRET-UNKNOWN-CODE" if unsafe else "invalid_value",
            "param":"SECRET-FIELD" if unsafe else "session.audio.input.transcription.delay",
            "message":"SECRET-DATA mock-key",
        }))
    async def frames():
        raise AssertionError("audio must never be uploaded before session.created")
        yield FRAME
    async def partial(_):
        raise AssertionError("partial must not be emitted")
    async with serve(upstream, "127.0.0.1", 0) as server:
        from websockets.asyncio.client import connect
        port = server.sockets[0].getsockname()[1]
        with unittest.TestCase().assertRaises(ApiASRProtocolError):
            await stream(config, frames(), partial,
                connector=lambda _uri, **kw: connect(f"ws://127.0.0.1:{port}", **kw))
    joined = "\n".join(logs.output)
    assert "phase=session_create kind=upstream_rejected" in joined
    assert "session_created_ms=None" in joined and "ws_connected_ms=None" not in joined
    if unsafe:
        assert "error_code=unknown param=other" in joined
    else:
        assert "error_code=invalid_value param=session.audio.input.transcription.delay" in joined
    assert "SECRET" not in joined and "mock-key" not in joined


class VolcengineRealtimeASRTests(unittest.TestCase):
    def test_http_rejection_safe_diagnostics(self):
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            asyncio.run(rejected_handshake(logs))

    def test_create_rejection_categorized_and_minimal_default_request(self):
        for unsafe in (False,True):
            with self.subTest(unsafe=unsafe), self.assertLogs("uvicorn.error", level="INFO") as logs:
                asyncio.run(rejected_session_create(logs, unsafe))


    def test_explicit_empty_audio_is_not_provider_failure(self):
        asyncio.run(empty_audio_terminal_is_normal())

    def test_automatic_segment_races_local_hint(self):
        for code in ("input_audio_buffer_commit_empty", "input_audio_buffer_commit_capacity"):
            with self.subTest(code=code):
                asyncio.run(auto_segment_races_hint(code))

    def test_short_240ms_tail_flush(self):
        asyncio.run(short_tail_flush())

    def test_missing_segment_rejected(self):
        asyncio.run(missing_segment_rejected())

    def test_segment_chain(self):
        check_segment_chain_revisions_and_gaps()

    def test_realtime_stream(self):
        check_realtime_stream_sends_before_commit_and_flushes_short_tail()

    def test_premature_terminal(self):
        check_premature_terminal_is_failure()

    def test_private_worker(self):
        with tempfile.TemporaryDirectory(prefix="od-asr-") as root:
            check_private_worker_unix_partial_and_final(Path(root))
