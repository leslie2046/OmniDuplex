import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import socket
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import uvicorn
from websockets.asyncio.client import connect

from omniduplex_native.api_tts import VllmTTS, settings_from_config
from omniduplex_native.api_tts_profile import SpeechUpdate
from omniduplex_native.api_tts_transport import TTSStageTransport
from omniduplex_native.api_tts_worker import create_app

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from realtime_paced_tts_fixture import PacedTTSFixture


def unix_socket_available():
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM):
            return True
    except PermissionError:
        return False


async def until(predicate, timeout=3):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(.01)


class PacedFixtureTest(unittest.IsolatedAsyncioTestCase):
    async def test_reject_wrong_path_key_and_config(self):
        async with PacedTTSFixture(duration_ms=80) as fixture:
            for endpoint, headers, config in (
                (fixture.endpoint + "/wrong", None, None),
                (fixture.endpoint, {"Authorization": "Bearer not-a-real-key"}, None),
                (fixture.endpoint, None, {"type": "invalid"}),
            ):
                async with connect(endpoint, proxy=None, additional_headers=headers) as ws:
                    if config:
                        await ws.send(json.dumps(config))
                    await asyncio.wait_for(ws.wait_closed(), 1)
                    self.assertEqual(ws.close_code, 1008)
            self.assertEqual(fixture.rejected, 3)
            self.assertEqual(fixture.utterances, [])

    def test_timing_bounds(self):
        for kwargs in ({"duration_ms": 0}, {"duration_ms": 15020}, {"duration_ms": 21},
                       {"chunk_ms": 10}, {"chunk_ms": 40, "duration_ms": 20}):
            with self.assertRaises(ValueError):
                PacedTTSFixture(**kwargs)
        self.assertEqual(PacedTTSFixture().duration_ms, 8000)

    async def test_default_eight_seconds_actual_adapter_ignores_proxy(self):
        async with PacedTTSFixture() as fixture:
            env = {"OMNI_TTS_API_PROVIDER": "vllm", "OMNI_TTS_API_MODEL": fixture.model,
                   "OMNI_TTS_API_VOICE": "Vivian", "OMNI_TTS_API_BASE_URL": fixture.base_url}
            profile, voice, language, instruct, *_ = settings_from_config(env)
            adapter = VllmTTS(profile, voice, language, instruct, {}, env=env)
            # Invalid loopback proxy addresses: no possible external request.
            proxies = {key: "http://127.0.0.1:1" for key in
                       ("http_proxy", "https_proxy", "all_proxy", "ws_proxy", "wss_proxy",
                        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "WS_PROXY", "WSS_PROXY")}
            with patch.dict(os.environ, proxies, clear=True):
                try:
                    await adapter.start()
                    started = asyncio.get_running_loop().time()
                    await adapter.append_text("fixture-only")
                    await adapter.finish()
                    async with asyncio.timeout(15):
                        frames = [frame async for frame in adapter.receive_audio()]
                    elapsed = asyncio.get_running_loop().time() - started
                    self.assertGreaterEqual(elapsed, 8.0)
                    self.assertLess(elapsed, 15)
                    record, = fixture.utterances
                    self.assertEqual(frames, [record.pcm(20)] * 400)
                    self.assertEqual(sum(map(len, frames)), 24000 * 2 * 8)
                    self.assertTrue(record.completed and record.eof and not record.cancelled)
                    self.assertEqual(fixture.connections, 1)
                    self.assertEqual(fixture.rejected, 0)
                finally:
                    await adapter.cancel()
            await until(lambda: fixture.active_connections == 0)

    async def test_worker_cancellation_recovers_and_success_reuses(self):
        async with PacedTTSFixture(duration_ms=400, chunk_ms=20) as fixture:
            with tempfile.TemporaryDirectory(prefix="od-paced-") as directory:
                path = str(Path(directory) / "tts.sock")
                env = {"OMNI_TTS_API_PROVIDER": "vllm", "OMNI_TTS_API_MODEL": fixture.model,
                       "OMNI_TTS_API_VOICE": "Vivian", "OMNI_TTS_API_BASE_URL": fixture.base_url}
                resolver = AsyncMock()
                options = settings_from_config(env)
                resolver.select.return_value = (options, env, ["Vivian"])
                route = {"route": "odt_" + "a" * 60, "connection_ref": "tts:model",
                         "model_id": fixture.model}
                # Never inherit actual observability credentials/endpoints.
                with patch.dict(os.environ, {"OMNI_OTEL_ENABLED": "0"}, clear=True):
                    app = create_app(resolver, max_concurrent=1)
                    uds = unix_socket_available()
                    binding = {"uds": path} if uds else {"host": "127.0.0.1", "port": 0}
                    server = uvicorn.Server(uvicorn.Config(app, **binding, log_level="critical"))
                    task = asyncio.create_task(server.serve())
                    tts = TTSStageTransport(path)
                    stack = ExitStack()
                    try:
                        await until(lambda: server.started)
                        if uds:
                            status_client = {"transport": httpx.AsyncHTTPTransport(uds=path)}
                            worker_url = "http://tts-api"
                        else:
                            # Restricted sandbox can deny AF_UNIX. Keep real HTTP/WS Worker,
                            # adapter and transport framing; replace only the dial with loopback TCP.
                            port = server.servers[0].sockets[0].getsockname()[1]
                            def loopback_dial(*, path, uri, **kwargs):
                                assert uri == "ws://tts-api/synthesize"
                                return connect(f"ws://127.0.0.1:{port}/synthesize", **kwargs)
                            stack.enter_context(patch("omniduplex_native.api_tts_transport.unix_connect",
                                                      loopback_dial))
                            status_client = {}
                            worker_url = f"http://127.0.0.1:{port}"
                        async def start(rid):
                            await tts.add_request_async(rid, "fixture-session",
                                SpeechUpdate(rid, "test-only", True, route=route))
                        async def event():
                            return await asyncio.wait_for(tts.get_output_async(), 3)
                        await start("old")
                        first = await event()
                        self.assertEqual(first.request_id, "old")
                        self.assertEqual(first.output.pcm, fixture.utterances[0].pcm(20))
                        await until(lambda: tts.outputs_queue.qsize() >= 2)
                        await tts.abort_requests_async(["old"])
                        await until(lambda: fixture.utterances[0].cancelled)
                        old_chunks = fixture.utterances[0].chunks
                        self.assertGreaterEqual(old_chunks, 3)
                        self.assertLess(old_chunks, 20)
                        self.assertFalse(fixture.utterances[0].completed)
                        await asyncio.sleep(.05)
                        self.assertEqual(fixture.utterances[0].chunks, old_chunks)
                        await until(lambda: fixture.active_connections == 0)

                        for rid, connection, index in (("new", 2, 0), ("reuse", 2, 1)):
                            started = asyncio.get_running_loop().time()
                            await start(rid)
                            outputs = []
                            while True:
                                result = await event()
                                self.assertEqual(result.request_id, rid)
                                self.assertIsNone(result.error)
                                if result.output.finish_reason:
                                    self.assertEqual(result.output.finish_reason, "stop")
                                    break
                                outputs.append(result.output.pcm)
                            self.assertGreaterEqual(asyncio.get_running_loop().time() - started, .40)
                            self.assertEqual(len(outputs), 20)
                            record = fixture.utterances[-1]
                            self.assertEqual((record.connection, record.index), (connection, index))
                            self.assertTrue(record.eof and record.completed and not record.cancelled)
                            self.assertEqual(outputs, [record.pcm(20)] * 20)
                        self.assertEqual(fixture.connections, 2)
                        self.assertEqual(fixture.rejected, 0)
                        async with httpx.AsyncClient(**status_client, trust_env=False) as client:
                            close_response = await client.post(worker_url + "/session/close",
                                                          json={"session": "fixture-session"})
                            self.assertEqual(close_response.status_code, 204)
                            await until(lambda: fixture.active_connections == 0)
                            status = (await client.get(worker_url + "/status")).json()
                            self.assertEqual((status["accepted"], status["released"], status["active"]),
                                             (3, 3, 0))
                    finally:
                        await tts.aclose()
                        server.should_exit = True
                        await asyncio.wait_for(task, 3)
                        stack.close()
