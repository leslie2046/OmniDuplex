"""GPU-free session pool, per-provider terminal boundaries and private close RPC."""
import asyncio
import base64
import json
from threading import Event, Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dataclasses import replace
from types import SimpleNamespace
import unittest

import httpx
from unittest.mock import AsyncMock, patch

from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from websockets.protocol import State
from websockets.exceptions import InvalidStatus, WebSocketException
from websockets.http11 import Response as HandshakeResponse
from websockets.datastructures import Headers

from omniduplex_native.api_tts import ADAPTERS, ResponseTTS, TTSError, TTSTiming, settings_from_config
from omniduplex_native.api_tts_connections import SessionConnections, connection_scope
from omniduplex_native.api_tts_routes import TTS_INFO, TTSResolver, PATH
from omniduplex_native.api_tts_transport import close_realtime_tts
from omniduplex_native.api_tts_worker import create_app

ROUTE = {"route": "odt_" + "a" * 60, "connection_ref": "tts:model", "model_id": "fixture-model"}


class Socket:
    def __init__(self, provider="vllm", *, legacy=False, wrong_index=False, error_after_audio=False):
        self.provider, self.legacy, self.wrong_index = provider, legacy, wrong_index
        self.error_after_audio = error_after_audio
        self.state = State.OPEN
        self.messages = []
        self.responses = asyncio.Queue()
        self.index = 0
        self.audio_started = False
        self.close_count = 0

    def emit(self, **event):
        self.responses.put_nowait(json.dumps(event))

    async def send(self, raw):
        data = json.loads(raw)
        self.messages.append(data)
        kind = data.get("type") or data.get("event")
        if self.provider == "volcengine_seed3":
            if kind == "init":
                self.emit(event="ready", session_id="fixture")
            elif kind == "text":
                self.emit(event="audio", audio=base64.b64encode(b"\x01\x02").decode())
            elif kind in {"flush", "close"}:
                reason = "FLUSHED" if kind == "flush" else "CLOSED"
                self.emit(event="final", is_final=True, reason="TTS_STREAM_FINAL_REASON_" + reason)
            return
        idx = self.index + int(self.wrong_index)
        ids = {} if self.legacy else {"utterance_index": idx, "sentence_index": 0}
        if kind == "input.text":
            if not self.audio_started:
                self.emit(type="audio.start", format="pcm", **ids)
                self.audio_started = True
            self.responses.put_nowait(b"\x03\x04")
        elif kind == "input.done":
            if self.error_after_audio:
                self.emit(type="error", message="fixture failure")
                return
            if not self.legacy:
                self.emit(type="audio.done", error=False, total_bytes=2, **ids)
            self.emit(type="session.done", total_sentences=1,
                      **({} if self.legacy else {"utterance_index": idx}))
            self.index += 1
            self.audio_started = False

    async def recv(self):
        return await self.responses.get()

    async def close(self):
        self.state = State.CLOSED
        self.close_count += 1


def env_for(provider):
    model = {"vllm": "fixture-model", "volcengine_seed3": "doubao-seed-tts-3.0",
             "qwen_audio": "qwen-audio-3.1-tts-flash", "cosyvoice": "cosyvoice-v3.5-flash",
             "volcengine": "seed-icl-2.0"}[provider]
    return {"OMNI_TTS_API_PROVIDER": provider, "OMNI_TTS_API_MODEL": model,
            "OMNI_TTS_API_VOICE": "fixture-voice", "OMNI_TTS_API_KEY": "mock-key",
            "OMNI_TTS_API_BASE_URL": "http://127.0.0.1:8000/v1"}


async def run_response(adapter):
    pcm = []
    async def audio(value):
        pcm.append(value)
    async def metric(*_, **__):
        pass
    response = ResponseTTS(adapter)
    response.start(audio=audio, metric=metric)
    await response.append_text("测试")
    await response.send_eof()
    await response.worker
    return pcm


class PoolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 1
        self.pool = SessionConnections(now=lambda: self.now, max_idle=2)

    async def store(self, session, provider="qwen_audio", scope=b"auth", ws=None):
        lease = self.pool.begin(session)
        await self.pool.take(lease, provider, scope)
        ws = ws or Socket()
        lease.pool[provider] = ws
        await self.pool.finish(lease, True)
        return ws

    async def test_same_session_and_scope_only(self):
        ws = await self.store("a")
        other = self.pool.begin("b")
        await self.pool.take(other, "qwen_audio", b"auth")
        self.assertFalse(other.pool)
        await self.pool.finish(other, False)
        same = self.pool.begin("a")
        await self.pool.take(same, "qwen_audio", b"auth")
        self.assertIs(same.pool["qwen_audio"], ws)
        await self.pool.finish(same, True)
        changed = self.pool.begin("a")
        await self.pool.take(changed, "qwen_audio", b"rotated")
        self.assertFalse(changed.pool)
        self.assertNotIn("a", self.pool.idle)
        await self.pool.finish(changed, False)
        await self.pool.shutdown()
        self.assertEqual(ws.close_count, 1)

    async def test_slow_stale_checkout_is_detached_without_close_ack(self):
        started, release = asyncio.Event(), asyncio.Event()
        class SlowSocket(Socket):
            async def close(self):
                started.set()
                await release.wait()
                await super().close()
        ws = await self.store("a", ws=SlowSocket())
        fresh = self.pool.begin("a")
        await asyncio.wait_for(self.pool.take(fresh, "qwen_audio", b"rotated"), .1)
        await asyncio.wait_for(started.wait(), .1)
        self.assertFalse(fresh.pool)
        self.assertNotIn("a", self.pool.idle)
        self.assertEqual(len(self.pool.retiring),1)
        self.assertEqual(ws.close_count,0)
        new = Socket()
        fresh.pool["qwen_audio"] = new
        await self.pool.finish(fresh,True)
        self.assertIs(self.pool.idle["a"].pool["qwen_audio"],new)
        release.set()
        await self.pool.close_session("a")
        self.assertEqual(ws.close_count,1)
        self.assertEqual(new.close_count,1)
        self.assertFalse(self.pool.retiring)

    async def test_retirement_bound_timeout_and_cancel_before_start(self):
        class SlowSocket(Socket):
            def __init__(self):
                super().__init__()
                self.transport=SimpleNamespace(abort=self.abort)
                self.aborts=0
            def abort(self):
                self.aborts+=1
                self.state=State.CLOSED
            async def close(self):
                await asyncio.Event().wait()
        with patch("omniduplex_native.api_tts_connections.MAX_RETIRING",1), \
             patch("omniduplex_native.api_tts_connections.RETIRE_TIMEOUT",.02):
            first,second=SlowSocket(),SlowSocket()
            self.pool.retire("a",{"qwen_audio":first},"qwen_audio","idle")
            self.pool.retire("b",{"qwen_audio":second},"qwen_audio","idle")
            self.assertEqual(len(self.pool.retiring),1)
            self.assertEqual(second.aborts,1)
            await self.pool.shutdown()
            self.assertEqual(first.aborts,1)
            self.assertFalse(self.pool.retiring)
        other=SessionConnections()
        third=SlowSocket()
        other.retire("c",{"qwen_audio":third},"qwen_audio","idle")
        task=next(iter(other.retiring))
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
        self.assertEqual(third.aborts,1)
        self.assertFalse(other.retiring)

    async def test_expiry_sweep_and_active_age_boundary(self):
        ws = await self.store("a")
        self.now = 52
        await self.pool.sweep()
        self.assertEqual(ws.close_count, 1)
        ws = await self.store("a")
        for t in range(92, 353, 40):
            self.now = t
            lease = self.pool.begin("a")
            await self.pool.take(lease, "qwen_audio", b"auth")
            self.assertIs(lease.pool["qwen_audio"], ws)
            await self.pool.finish(lease, True)
        # At the total-age limit no active lease was killed midway.
        self.now = 353
        await self.pool.sweep()
        self.assertEqual(ws.close_count, 1)

    async def test_active_task_crosses_soft_age_without_interrupt(self):
        ws = await self.store("a")
        self.now = 2
        lease = self.pool.begin("a")
        await self.pool.take(lease, "qwen_audio", b"auth")
        self.now = 302
        await self.pool.sweep()
        self.assertEqual(ws.state, State.OPEN)
        await self.pool.finish(lease, True)
        self.assertEqual(ws.state, State.CLOSED)
        self.assertFalse(self.pool.idle)

    async def test_overlap_old_completion_cannot_overwrite_new(self):
        old = self.pool.begin("a")
        await self.pool.take(old, "qwen_audio", b"auth")
        older_socket = Socket()
        old.pool["qwen_audio"] = older_socket
        new = self.pool.begin("a")
        await self.pool.take(new, "qwen_audio", b"auth")
        self.assertFalse(new.pool)
        newer_socket = Socket()
        new.pool["qwen_audio"] = newer_socket
        await self.pool.finish(new, True)
        await self.pool.finish(old, False)
        self.assertIs(self.pool.idle["a"].pool["qwen_audio"], newer_socket)
        self.assertEqual(older_socket.close_count, 1)

    async def test_limit_close_tombstone_and_failure(self):
        a = await self.store("a")
        b = await self.store("b")
        c = await self.store("c")
        self.assertEqual(a.close_count, 1)
        await self.pool.close_session("b")
        self.assertEqual(b.close_count, 1)
        with self.assertRaises(ValueError):
            self.pool.begin("b")
        denied = self.pool.begin("c")
        await self.pool.finish(denied, False)
        self.assertEqual(c.close_count, 1)
        self.assertFalse(self.pool.idle)

    async def test_explicit_close_cancels_active_and_other_session_survives(self):
        ready = asyncio.Event()
        async def work():
            lease = self.pool.begin("a")
            await self.pool.take(lease, "qwen_audio", b"auth")
            lease.pool["qwen_audio"] = Socket()
            ready.set()
            try:
                await lease.closing.wait()
            finally:
                self.assertTrue(lease.session_closed)
                await self.pool.finish(lease, False)
        task = asyncio.create_task(work())
        await ready.wait()
        other = await self.store("b")
        await self.pool.close_session("a")
        self.assertTrue(task.done())
        self.assertEqual(other.state, State.OPEN)
        await self.pool.shutdown()
        self.assertEqual(other.state, State.CLOSED)

    def test_scope_auth_rotation_and_sticky_parameters(self):
        for provider in ("qwen_audio", "cosyvoice", "volcengine", "volcengine_seed3", "vllm"):
            env = env_for(provider)
            profile, voice, language, instruct, *_ = settings_from_config(env)
            baseline = connection_scope(ROUTE, profile, voice, language, instruct, env)
            self.assertNotEqual(baseline, connection_scope(ROUTE, profile, voice, language, instruct,
                {**env, "OMNI_TTS_API_KEY": "rotated"}))
            changed = connection_scope(ROUTE, profile, "new-voice", language, instruct, env)
            self.assertEqual(baseline == changed, provider in {"qwen_audio", "cosyvoice", "volcengine"})


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_adapter_stale_preconnect_retired_before_synthesis(self):
        con=SessionConnections()
        started,release=asyncio.Event(),asyncio.Event()
        class StaleSocket(Socket):
            async def close(self):
                started.set()
                await release.wait()
                await super().close()
        old=StaleSocket()
        old.emit(type="unexpected")
        new=Socket()
        env=env_for("vllm")
        profile,voice,language,instruct,*_=settings_from_config(env)
        adapter=ADAPTERS["vllm"](profile,voice,language,instruct,{"vllm":old},env=env,
                 managed=True,reuse_meta={"preconnected":True},
                 retire_idle=lambda ws,reason,meta:con.retire_socket("s","vllm",ws,reason,meta))
        with patch("omniduplex_native.api_tts.connect",AsyncMock(return_value=new)):
            self.assertFalse(await asyncio.wait_for(adapter.open(),.1))
        self.assertIs(adapter.ws,new)
        await asyncio.wait_for(started.wait(),.1)
        self.assertEqual(old.close_count,0)
        self.assertEqual(old.messages,[])
        release.set()
        await con.shutdown()
        self.assertEqual(old.close_count,1)
        await adapter.cancel()
        self.assertEqual(new.close_count,1)

    async def test_resolver_timing_optional_and_sanitized(self):
        env = env_for("vllm")
        resolver = TTSResolver("http://127.0.0.1:18145" + PATH, "a"*32)
        def handler(request):
            self.assertEqual(json.loads(request.content), ROUTE)
            return httpx.Response(200, json={"descriptor": ROUTE,
                    "config": {"env": env, "voices": ["fixture-voice"]},
                    "timings": {"resolver_queue_ms": 0, "resolver_choice_ms": 27,
                                "resolver_lookup_ms": -1, "resolver_config_ms": "private"}})
        t = TTSTiming()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            selected, _, voices = await resolver.select(ROUTE, client, timing=t)
        self.assertEqual(selected[0].name, "vllm")
        self.assertEqual(voices, ["fixture-voice"])
        self.assertEqual(t.points["resolver_queue_ms"], 0)
        self.assertEqual(t.points["resolver_choice_ms"], 27)
        self.assertIsNone(t.points["resolver_lookup_ms"])
        self.assertIsNone(t.points["resolver_config_ms"])

    async def test_real_http_resolver_connection_reuse_and_boundaries(self):
        env = env_for("vllm")
        # Real loopback HTTP/1.1 only, without any upstream or credential.
        body = json.dumps({"descriptor": ROUTE, "config": {"env": env,
                         "voices": ["fixture-voice"] + ["fixture-%d" % n for n in range(3050)]},
                          "timings": {"resolver_server_input_ms": 1, "resolver_server_return_ms": 2}}).encode()
        arrivals = []
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *_):
                pass
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                arrivals.append(self.client_address)
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-OD-Resolver-Encode-Ms", "3")
                self.send_header("X-OD-Resolver-Handler-Ms", "PRIVATE")
                self.end_headers()
                self.wfile.write(body)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        resolver = TTSResolver("http://127.0.0.1:%d%s" % (server.server_port, PATH), "a"*32)
        try:
            cold, warm = TTSTiming(), TTSTiming()
            async with httpx.AsyncClient(trust_env=False) as client:
                for timing in (cold, warm):
                    await resolver.select(ROUTE, client, timing=timing)
        finally:
            await asyncio.to_thread(server.shutdown)
            server.server_close()
            thread.join()
        self.assertEqual(len(arrivals), 2)
        self.assertEqual(arrivals[0], arrivals[1])
        self.assertIsNotNone(cold.points["resolver_tcp_start_ms"])
        self.assertIsNotNone(cold.points["resolver_tcp_end_ms"])
        self.assertIsNone(warm.points["resolver_tcp_start_ms"])
        self.assertIsNone(warm.points["resolver_tcp_end_ms"])
        for timing in (cold, warm):
            points = timing.points
            sequence = [points[p] for p in ("resolver_http_start_ms", "resolver_request_sent_ms",
                        "resolver_headers_ms", "resolver_body_ms", "resolver_json_ms", "resolver_validated_ms")]
            self.assertEqual(sequence, sorted(sequence))
            self.assertEqual(points["resolver_body_bytes"], len(body))
            self.assertEqual(points["resolver_server_input_ms"], 1)
            self.assertEqual(points["resolver_server_return_ms"], 2)
            self.assertEqual(points["resolver_server_encode_ms"], 3)
            self.assertIsNone(points["resolver_server_handler_ms"])
            self.assertIsNone(points["resolver_tls_start_ms"])
            self.assertNotIn("fixture-voice", str(points))
            self.assertNotIn("mock-key", str(points))
            self.assertNotIn("PRIVATE", str(points))

    async def test_seed3_and_vllm_reuse_complete_boundaries_and_fresh_preview(self):
        for provider in ("vllm", "volcengine_seed3"):
            env = env_for(provider)
            profile, voice, language, instruct, *_ = settings_from_config(env)
            pool, meta = {}, {}
            ws = Socket(provider)
            with patch("omniduplex_native.api_tts.connect", AsyncMock(return_value=ws)) as connect:
                for _ in range(2):
                    adapter = ADAPTERS[provider](profile, voice, language, instruct, pool, env=env,
                                                managed=True, reuse_meta=meta)
                    self.assertEqual(len(await run_response(adapter)), 1)
                    self.assertIs(pool[provider], ws)
                self.assertEqual(connect.await_count, 1)
            field = "type" if provider == "vllm" else "event"
            msgs = [m[field] for m in ws.messages]
            self.assertEqual(msgs.count("session.config" if provider == "vllm" else "init"), 1)
            self.assertEqual(msgs.count("input.done" if provider == "vllm" else "flush"), 2)
            await meta["close"](ws)
            self.assertEqual(ws.state, State.CLOSED)
            direct = Socket(provider)
            with patch("omniduplex_native.api_tts.connect", AsyncMock(return_value=direct)):
                self.assertEqual(len(await run_response(ADAPTERS[provider](profile, voice, language, instruct,
                                                                           {}, env=env))), 1)
            self.assertEqual(direct.state, State.CLOSED)
            if provider == "volcengine_seed3":
                self.assertEqual(direct.messages[-1], {"event": "close"})

    async def test_vllm_legacy_fallback_and_wrong_utterance_rejected(self):
        env = env_for("vllm")
        profile, voice, language, instruct, *_ = settings_from_config(env)
        for wrong in (False, True):
            ws = Socket("vllm", legacy=not wrong, wrong_index=wrong)
            pool = {}
            with patch("omniduplex_native.api_tts.connect", AsyncMock(return_value=ws)):
                adapter = ADAPTERS["vllm"](profile, voice, language, instruct, pool, env=env, managed=True)
                if wrong:
                    with self.assertRaises(TTSError):
                        await run_response(adapter)
                else:
                    self.assertEqual(len(await run_response(adapter)), 1)
            self.assertFalse(pool)
            self.assertEqual(ws.state, State.CLOSED)

    async def test_seed3_closed_cannot_be_returned_as_flush_completion(self):
        env = env_for("volcengine_seed3")
        profile, voice, language, instruct, *_ = settings_from_config(env)
        ws = Socket("volcengine_seed3")
        adapter = ADAPTERS["volcengine_seed3"](profile, voice, language, instruct, {}, env=env, managed=True)
        with patch("omniduplex_native.api_tts.connect", AsyncMock(return_value=ws)):
            await adapter.start()
        ws.emit(event="final", is_final=True, reason="TTS_STREAM_FINAL_REASON_CLOSED")
        with self.assertRaises(TTSError):
            await adapter.read_event()
        await adapter.cancel()

    async def test_close_hook_is_private_optional_and_bounded(self):
        fake = AsyncMock()
        fake.__aenter__.return_value.post.return_value.raise_for_status = lambda: None
        with patch("omniduplex_native.api_tts_transport.httpx.AsyncClient", return_value=fake):
            await close_realtime_tts(SimpleNamespace(runtime_config={}, session_id="plain"))
            fake.__aenter__.assert_not_awaited()
            await close_realtime_tts(SimpleNamespace(runtime_config={TTS_INFO: {}}, session_id="owned"))
            fake.__aenter__.return_value.post.assert_awaited_once_with(
                "http://tts-api/session/close", json={"session": "owned"})


class WorkerRPC(unittest.TestCase):
    def test_phase_summary_seed3_cold_reuse_failure_and_cancel(self):
        env = env_for("volcengine_seed3")
        route = {**ROUTE, "model_id": env["OMNI_TTS_API_MODEL"]}
        waiting = Event()
        selects = []
        async def select(value, http, *, timing, compact=False, requested_voice=None):
            selects.append(1)
            if len(selects) == 4:
                waiting.set()
            timing.resolver({"resolver_queue_ms": 1, "resolver_available_ms": 20,
                             "resolver_choice_ms": 30, "resolver_config_ms": 3,
                             "resolver_lookup_ms": 55, "private": "fixture-key"})
            return settings_from_config(env), env, ["fixture-voice"]
        sockets, events = [], []
        async def connect(*_, **__):
            if len(sockets) == 1:
                raise OSError("private handshake error")
            socket = Socket("volcengine_seed3")
            sockets.append(socket)
            return socket
        def capture(component, event, **fields):
            events.append((event, fields))
        with (patch("omniduplex_native.api_tts.connect", side_effect=connect),
              patch("omniduplex_native.otel_logs.emit_detail", side_effect=capture),
              self.assertLogs("uvicorn.error", level="INFO") as logs,
              TestClient(create_app(SimpleNamespace(select=select))) as client):
            for _ in range(2):
                with client.websocket_connect("/synthesize") as ws:
                    ws.send_json({"session": "private-session", "route": route, "text": "测试", "done": True})
                    self.assertEqual(ws.receive_bytes(), b"\x01\x02")
                    self.assertTrue(ws.receive_json()["done"])
            with client.websocket_connect("/synthesize") as ws:
                ws.send_json({"session": "other", "route": route, "text": "测试", "done": True})
                self.assertIn("error", ws.receive_json())
            with client.websocket_connect("/synthesize") as ws:
                ws.send_json({"session": "private-session", "route": route, "text": " ", "done": False})
                # Wait until the owner lease exists, then close while no effective text exists.
                self.assertTrue(waiting.wait(2))
                self.assertEqual(client.post("/session/close", json={"session": "private-session"}).status_code, 204)
                with self.assertRaises(WebSocketDisconnect):
                    ws.receive_json()
        rows = [fields for event, fields in events if event == "provider.request.timing.finished"]
        self.assertEqual([row["outcome"] for row in rows], ["success", "success", "failed", "cancelled"])
        cold, reuse, failure, cancelled = rows
        self.assertEqual(cold["connection_id"], reuse["connection_id"])
        self.assertNotEqual(cold["request_ref"], reuse["request_ref"])
        starts = [fields["request_ref"] for event, fields in events if event == "provider.request.started"]
        self.assertEqual(starts, [r["request_ref"] for r in rows[:3]])
        self.assertEqual(cold["timing"]["resolver_choice_ms"], 30)
        self.assertTrue(reuse["reused"])
        for point in ("ws_open_start_ms", "ws_open_end_ms", "provider_init_start_ms",
                      "provider_init_sent_ms", "provider_ready_ms"):
            self.assertIsNone(reuse["timing"][point])
        ordered = ("accepted_ms", "first_frame_ms", "resolver_start_ms", "resolver_end_ms",
                   "pool_start_ms", "pool_end_ms", "first_effective_text_ms", "adapter_start_ms",
                   "ws_open_start_ms", "ws_open_end_ms", "provider_init_start_ms",
                   "provider_init_sent_ms", "provider_ready_ms", "adapter_ready_ms",
                   "append_start_ms", "wire_text_start_ms", "first_pcm_ms", "total_ms")
        values = [cold["timing"][p] for p in ordered]
        self.assertEqual(values, sorted(values))
        self.assertIsNotNone(cold["timing"]["wire_text_sent_ms"])
        self.assertIsNone(failure["timing"]["ws_open_end_ms"])
        self.assertIsNone(failure["timing"]["first_pcm_ms"])
        self.assertIsNone(cancelled["timing"]["first_effective_text_ms"])
        self.assertIsNone(cancelled["timing"]["adapter_start_ms"])
        for value in ("private-session", "fixture-key", "private handshake error", "测试"):
            self.assertNotIn(value, str(rows))
            self.assertNotIn(value, "\n".join(logs.output))
        self.assertEqual(sum("API TTS timing " in line for line in logs.output), 4)

    def test_same_session_multiple_replies_close_and_readmission(self):
        env = env_for("vllm")
        resolver = AsyncMock()
        resolver.select.return_value = (settings_from_config(env), env, ["fixture-voice"])
        sockets = []
        async def connect(*_, **__):
            ws = Socket("vllm")
            sockets.append(ws)
            return ws
        with patch("omniduplex_native.api_tts.connect", side_effect=connect), TestClient(create_app(resolver)) as client:
            def call(session, route=ROUTE):
                with client.websocket_connect("/synthesize") as ws:
                    ws.send_json({"session": session, "route": route, "text": "测试", "done": True})
                    self.assertEqual(ws.receive_bytes(), b"\x03\x04")
                    self.assertTrue(ws.receive_json()["done"])
            call("a")
            call("a")
            self.assertEqual(len(sockets), 1)
            call("b")
            self.assertEqual(len(sockets), 2)
            self.assertEqual(client.post("/session/close", json={"session": "a"}).status_code, 204)
            self.assertEqual(sockets[0].state, State.CLOSED)
            self.assertEqual(sockets[1].state, State.OPEN)
            with client.websocket_connect("/synthesize") as ws:
                ws.send_json({"session": "a", "route": ROUTE, "text": "late", "done": True})
                self.assertIn("error", ws.receive_json())
            call("b")
            self.assertEqual(len(sockets), 2)
            self.assertEqual(resolver.select.await_count, 4)
            self.assertEqual(client.get("/status").json()["active"], 0)
        self.assertEqual(sockets[1].state, State.CLOSED)

    def test_resolver_rejection_retires_idle_without_tombstone(self):
        env = env_for("vllm")
        resolver = AsyncMock()
        result = (settings_from_config(env), env, ["fixture-voice"])
        resolver.select.side_effect = [result, result, TTSError("stale route"), result, result]
        sockets = []
        async def connect(*_, **__):
            ws = Socket("vllm")
            sockets.append(ws)
            return ws
        with patch("omniduplex_native.api_tts.connect", side_effect=connect), TestClient(create_app(resolver)) as client:
            def turn(session, fail=False):
                with client.websocket_connect("/synthesize") as ws:
                    ws.send_json({"session":session,"route":ROUTE,"text":"测试","done":True})
                    if fail:
                        self.assertIn("error", ws.receive_json())
                    else:
                        self.assertEqual(ws.receive_bytes(), b"\x03\x04")
                        self.assertTrue(ws.receive_json()["done"])
            turn("a")
            turn("b")
            turn("a",fail=True)
            self.assertEqual(len(sockets),2)
            self.assertEqual(sockets[0].state,State.CLOSED)
            self.assertEqual(sockets[1].state,State.OPEN)
            turn("b")
            self.assertEqual(len(sockets),2)
            turn("a")
            self.assertEqual(len(sockets),3)

    def test_route_rotation_remote_close_and_one_failed_turn(self):
        env = env_for("vllm")
        resolver = AsyncMock()
        resolver.select.return_value = (settings_from_config(env), env, ["fixture-voice"])
        sockets = []
        async def connect(*_, **__):
            ws = Socket("vllm", wrong_index=(len(sockets) == 2))
            sockets.append(ws)
            return ws
        with patch("omniduplex_native.api_tts.connect", side_effect=connect), TestClient(create_app(resolver)) as client:
            def call(route, *, error=False):
                with client.websocket_connect("/synthesize") as ws:
                    ws.send_json({"session":"a", "route":route, "text":"测试", "done":True})
                    if error:
                        self.assertIn("error", ws.receive_json())
                    else:
                        self.assertEqual(ws.receive_bytes(), b"\x03\x04")
                        self.assertTrue(ws.receive_json()["done"])
            call(ROUTE)
            changed = {**ROUTE, "route":"odt_" + "b" * 60}
            call(changed)
            self.assertEqual(sockets[0].state, State.CLOSED)
            sockets[1].state = State.CLOSED  # upstream closed idle connection
            call(changed, error=True)
            self.assertEqual(len(sockets), 3)  # no replay/retry
            self.assertEqual(sockets[2].state, State.CLOSED)
            call(changed)
            self.assertEqual(len(sockets), 4)
            self.assertEqual(client.get("/status").json()["active"], 0)

    def test_private_close_cancels_active_worker_and_keeps_other_session(self):
        env = env_for("vllm")
        resolver = AsyncMock()
        resolver.select.return_value = (settings_from_config(env), env, ["fixture-voice"])
        sockets = []
        async def connect(*_, **__):
            ws = Socket("vllm")
            sockets.append(ws)
            return ws
        with patch("omniduplex_native.api_tts.connect", side_effect=connect), TestClient(create_app(resolver)) as client:
            with client.websocket_connect("/synthesize") as other:
                other.send_json({"session":"b","route":ROUTE,"text":"测试","done":True})
                self.assertEqual(other.receive_bytes(), b"\x03\x04")
                self.assertTrue(other.receive_json()["done"])
            with client.websocket_connect("/synthesize") as active:
                active.send_json({"session":"a","route":ROUTE,"text":"测试","done":False})
                self.assertEqual(active.receive_bytes(), b"\x03\x04")
                self.assertEqual(client.post("/session/close", json={"session":"a"}).status_code, 204)
                with self.assertRaises(WebSocketDisconnect):
                    active.receive_json()
            self.assertEqual(sockets[1].state, State.CLOSED)
            self.assertEqual(sockets[0].state, State.OPEN)
            self.assertEqual(client.get("/status").json()["active"], 0)

    def test_provider_handshake_transport_timeout_and_auth_failures_are_per_turn(self):
        env = env_for("vllm")
        resolver = AsyncMock()
        resolver.select.return_value = (settings_from_config(env), env, ["fixture-voice"])
        failures = [OSError("fixture DNS"), TimeoutError("fixture timeout"),
                    InvalidStatus(HandshakeResponse(401, "Unauthorized", Headers())),
                    WebSocketException("fixture protocol")]
        for failure in failures:
            attempts = []
            async def connect(*_, **__):
                attempts.append(1)
                if len(attempts) == 1:
                    raise failure
                return Socket("vllm")
            with self.subTest(failure=type(failure).__name__):
                with patch("omniduplex_native.api_tts.connect", side_effect=connect), TestClient(create_app(resolver)) as client:
                    with client.websocket_connect("/synthesize") as ws:
                        ws.send_json({"session":"a","route":ROUTE,"text":"测试","done":True})
                        self.assertEqual(ws.receive_json(), {"error":"API TTS synthesis failed"})
                    self.assertEqual(len(attempts), 1)
                    with client.websocket_connect("/synthesize") as ws:
                        ws.send_json({"session":"a","route":ROUTE,"text":"下一轮","done":True})
                        self.assertEqual(ws.receive_bytes(), b"\x03\x04")
                        self.assertTrue(ws.receive_json()["done"])
                    self.assertEqual(len(attempts), 2)

    def test_seed3_sticky_parameter_change_reopens_connection(self):
        env = env_for("volcengine_seed3")
        resolver = AsyncMock()
        resolver.select.return_value = (settings_from_config(env), env, ["fixture-voice"])
        sockets = []
        async def connect(*_, **__):
            ws = Socket("volcengine_seed3")
            sockets.append(ws)
            return ws
        route = {**ROUTE, "model_id":env["OMNI_TTS_API_MODEL"]}
        with patch("omniduplex_native.api_tts.connect", side_effect=connect), TestClient(create_app(resolver)) as client:
            def call(rate):
                with client.websocket_connect("/synthesize") as ws:
                    ws.send_json({"session":"a","route":route,"text":"测试","done":True,
                                  "parameters":{"rate":rate}})
                    self.assertEqual(ws.receive_bytes(), b"\x01\x02")
                    self.assertTrue(ws.receive_json()["done"])
            call(1.0)
            call(1.0)
            self.assertEqual(len(sockets), 1)
            call(1.25)
            self.assertEqual(len(sockets), 2)
            self.assertEqual(sockets[0].messages[-1], {"event":"close"})
            self.assertEqual(sockets[0].state, State.CLOSED)
            self.assertEqual(sockets[1].messages[0]["voice_settings"]["speed"], 1.25)

    def test_partial_audio_failure_has_no_replay_and_next_reply_recovers(self):
        env = env_for("vllm")
        resolver = AsyncMock()
        resolver.select.return_value = (settings_from_config(env), env, ["fixture-voice"])
        sockets = []
        async def connect(*_, **__):
            ws = Socket("vllm", error_after_audio=not sockets)
            sockets.append(ws)
            return ws
        with patch("omniduplex_native.api_tts.connect", side_effect=connect), TestClient(create_app(resolver)) as client:
            for expected in ({"error":"API TTS synthesis failed"}, {"done":True}):
                with client.websocket_connect("/synthesize") as ws:
                    ws.send_json({"session":"a","route":ROUTE,"text":"测试","done":True})
                    self.assertEqual(ws.receive_bytes(), b"\x03\x04")
                    terminal = ws.receive_json()
                    self.assertEqual({k:terminal[k] for k in expected}, expected)
            self.assertEqual(len(sockets), 2)
            self.assertEqual(sockets[0].state, State.CLOSED)
            self.assertEqual(sum(msg["type"] == "input.text" for msg in sockets[0].messages), 1)


    def test_seed3_failure_diagnostics_fresh_reused_and_next_turn(self):
        env = env_for("volcengine_seed3")
        resolver = AsyncMock()
        resolver.select.return_value = (settings_from_config(env), env, ["fixture-voice"])
        sockets = []
        attempts = []
        secret = "SENSITIVE_UPSTREAM_RESPONSE"
        class SeedSocket(Socket):
            def __init__(self, failure_batch=None, after_audio=False, unknown=False):
                super().__init__("volcengine_seed3")
                self.failure_batch = failure_batch
                self.after_audio = after_audio
                self.unknown = unknown
                self.batch = 0

            async def send(self, raw):
                data = json.loads(raw)
                if data.get("event") == "text":
                    self.batch += 1
                    if self.batch == self.failure_batch:
                        self.messages.append(data)
                        if self.after_audio:
                            self.emit(event="audio", audio=base64.b64encode(b"\x01\x02").decode())
                        self.emit(event="error", error={
                            "type": secret if self.unknown else "validation_error",
                            "code": secret if self.unknown else "invalid_text",
                            "param": secret if self.unknown else "content",
                            "message": secret, "request_id": secret,
                        })
                        return
                await super().send(raw)

        async def connect(*_, **__):
            attempts.append(1)
            if len(attempts) == 1:
                raise InvalidStatus(HandshakeResponse(429, secret, Headers()))
            ws = (SeedSocket(failure_batch=2) if len(attempts) == 2
                  else SeedSocket(failure_batch=1, unknown=True) if len(attempts) == 3
                  else SeedSocket(failure_batch=1, after_audio=True) if len(attempts) == 4
                  else SeedSocket())
            sockets.append(ws)
            return ws

        with patch("omniduplex_native.api_tts.connect", side_effect=connect), \
                self.assertLogs("uvicorn.error", level="INFO") as logs, \
                TestClient(create_app(resolver)) as client:
            route = {**ROUTE, "model_id": env["OMNI_TTS_API_MODEL"]}
            def call(success, audio=False):
                with client.websocket_connect("/synthesize") as ws:
                    ws.send_json({"session": "same-session", "route": route, "text": "测试", "done": True})
                    if audio:
                        self.assertEqual(ws.receive_bytes(), b"\x01\x02")
                    terminal = ws.receive_json()
                    if success:
                        self.assertTrue(terminal["done"])
                    else:
                        self.assertEqual(terminal, {"error": "API TTS synthesis failed"})
            call(False)  # new handshake rejected
            self.assertEqual(len(attempts), 1)
            call(True, audio=True)  # new success, available for reuse
            call(False)  # reused provider error, no automatic replay
            self.assertEqual(len(attempts), 2)
            self.assertEqual(sockets[0].state, State.CLOSED)
            call(False)  # new provider error, unknown sensitive fields
            self.assertEqual(len(attempts), 3)
            self.assertEqual(sockets[1].state, State.CLOSED)
            call(False, audio=True)  # first PCM already attempted, no replay
            self.assertEqual(len(attempts), 4)
            self.assertEqual(sockets[2].state, State.CLOSED)
            call(True, audio=True)  # same realtime session recovers
            self.assertEqual(len(attempts), 5)
            self.assertEqual(client.get("/status").json()["active"], 0)
            self.assertEqual([sum(m["event"] == "text" for m in ws.messages) for ws in sockets], [2, 1, 1, 1])

        failures = [line for line in logs.output if "API TTS synthesis failed" in line]
        self.assertEqual(len(failures), 4)
        self.assertIn("upstream_phase=handshake kind=http_rejected reused=False http_status=429", failures[0])
        self.assertIn("kind=upstream_rejected reused=True", failures[1])
        self.assertIn("error_type=validation_error error_code=invalid_text param=content", failures[1])
        self.assertIn("error_type=unknown error_code=unknown param=unknown", failures[2])
        self.assertIn("first_audio_attempted=True", failures[3])
        self.assertNotIn(secret, "\n".join(logs.output))
        self.assertNotIn("mock-key", "\n".join(logs.output))
        self.assertNotIn("测试", "\n".join(logs.output))
