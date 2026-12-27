import asyncio
from contextlib import ExitStack, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from omniduplex_native.api_tts import VllmTTS, settings_from_config
from omniduplex_native.api_tts_profile import SpeechUpdate
from omniduplex_native.api_tts_transport import TTSStageTransport
from omniduplex_native.api_tts_worker import create_app

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from realtime_paced_tts_fixture import PacedTTSFixture, STAGING_MODEL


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
                        async def fragments(rid):
                            # Model deltas may split even short replies into dozens
                            # of separate legal, nonempty provider text frames.
                            for _ in range(64):
                                await tts.append_text_async(SpeechUpdate(rid, "x"))
                            await tts.append_text_async(SpeechUpdate(rid, "", True))
                        async def start(rid, *, fragmented=False, defer=False):
                            await tts.add_request_async(rid, "fixture-session",
                                SpeechUpdate(rid, "test-only", not (fragmented or defer), route=route))
                            if fragmented:
                                await fragments(rid)
                        async def event():
                            return await asyncio.wait_for(tts.get_output_async(), 3)
                        await start("old", defer=True)
                        first = await event()
                        self.assertEqual(first.request_id, "old")
                        self.assertEqual(first.output.pcm, fixture.utterances[0].pcm(20))
                        await fragments("old")
                        await until(lambda: fixture.utterances[0].text_frames == 65)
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
                            await start(rid, fragmented=True)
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
                        self.assertEqual(fixture.summary()["accepted_text_frames"], 195)
                        self.assertEqual(fixture.summary()["rejection_reasons"], {})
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


# Synthetic deterministic token only. Never use a real key in the tests.
FIXTURE_KEY = "od_fixture_" + "a" * 64
FIXTURE_CLI = Path(__file__).resolve().parents[1] / "scripts" / "realtime-v04-tts-fixture.py"


def staging_fixture(**options):
    return PacedTTSFixture(duration_ms=80, model=STAGING_MODEL,
                           staging_token=FIXTURE_KEY, **options)


class StagingFixtureTest(unittest.IsolatedAsyncioTestCase):
    async def test_actual_adapter_preserves_total_text_budget_and_reports_reason(self):
        async with staging_fixture() as fixture:
            env = {"OMNI_TTS_API_PROVIDER": "vllm", "OMNI_TTS_API_MODEL": STAGING_MODEL,
                   "OMNI_TTS_API_VOICE": "vivian", "OMNI_TTS_API_BASE_URL": fixture.base_url,
                   "OMNI_TTS_API_KEY": FIXTURE_KEY}
            profile, voice, language, instruct, *_ = settings_from_config(env)
            adapter = VllmTTS(profile, voice, language, instruct, {}, env=env)
            try:
                await adapter.start()
                for _ in range(8):
                    await adapter.append_text("x" * 1024)
                await adapter.append_text("x")
                await until(lambda: fixture.rejected == 1)
                self.assertEqual(fixture.summary()["rejection_reasons"], {"text_budget": 1})
                self.assertEqual(fixture.summary()["accepted_text_chars"], 8192)
                self.assertEqual(fixture.summary()["accepted_text_frames"], 8)
                self.assertNotIn(FIXTURE_KEY, json.dumps(fixture.summary()))
            finally:
                await adapter.cancel()

    def test_reject_real_key_and_nonpreset_configuration(self):
        for kwargs in ({"staging_token": "real-provider-not-allowed", "model": STAGING_MODEL},
                       {"staging_token": FIXTURE_KEY}, {"staging_token": FIXTURE_KEY, "model": STAGING_MODEL,
                                                      "language": "English"}):
            with self.assertRaisesRegex(ValueError, "Invalid synthetic staging fixture configuration"):
                PacedTTSFixture(**kwargs)

    async def test_authentication_actual_adapter_and_total_utterance_budget(self):
        async with staging_fixture() as fixture:
            self.assertTrue(fixture.base_url.startswith("http://127.0.0.1:"))
            for headers in (None, {"Authorization": "Bearer wrong"},
                            {"Authorization": "Bearer od_fixture_" + "b" * 64},
                            [("Authorization", "Bearer " + FIXTURE_KEY),
                             ("Authorization", "Bearer " + FIXTURE_KEY)]):
                async with connect(fixture.endpoint, proxy=None, additional_headers=headers) as ws:
                    await asyncio.wait_for(ws.wait_closed(), 1)
                    self.assertEqual(ws.close_code, 1008)
            self.assertEqual(fixture.rejected, 4)
            self.assertEqual(fixture.connections, 0)
            env = {"OMNI_TTS_API_PROVIDER": "vllm", "OMNI_TTS_API_MODEL": STAGING_MODEL,
                   "OMNI_TTS_API_VOICE": "vivian", "OMNI_TTS_API_BASE_URL": fixture.base_url,
                   "OMNI_TTS_API_LANGUAGE": "Chinese", "OMNI_TTS_API_KEY": FIXTURE_KEY}
            profile, voice, language, instruct, *_ = settings_from_config(env)
            pool, meta = {}, {}
            for index in range(5):
                adapter = VllmTTS(profile, voice, language, instruct, pool, env=env,
                                  managed=True, reuse_meta=meta)
                try:
                    await adapter.start()
                    await adapter.append_text("fixture-only")
                    if index < 4:
                        await adapter.finish()
                        async with asyncio.timeout(2):
                            output = [frame async for frame in adapter.receive_audio()]
                        record = fixture.utterances[-1]
                        self.assertEqual(record.index, index)
                        self.assertTrue(record.completed)
                        self.assertEqual(output, [record.pcm(20)] * 4)
                        await adapter.release()
                    else:
                        with self.assertRaises(ConnectionClosed):
                            async with asyncio.timeout(2):
                                async for _ in adapter.receive_audio():
                                    self.fail("PCM after exhausted fixture budget")
                finally:
                    await adapter.cancel()
            self.assertEqual(fixture.connections, 1)
            self.assertEqual(len(fixture.utterances), 4)
            await until(lambda: fixture.active_connections == 0)

    async def test_connection_and_concurrency_budget(self):
        async with staging_fixture() as fixture:
            hdr = {"Authorization": "Bearer " + FIXTURE_KEY}
            first = await connect(fixture.endpoint, proxy=None, additional_headers=hdr)
            second = await connect(fixture.endpoint, proxy=None, additional_headers=hdr)
            try:
                await until(lambda: fixture.active_connections == 2)
                async with connect(fixture.endpoint, proxy=None, additional_headers=hdr) as ws:
                    await asyncio.wait_for(ws.wait_closed(), 1)
                    self.assertEqual(ws.close_code, 1008)
            finally:
                await first.close()
                await second.close()
            await until(lambda: fixture.active_connections == 0)
            for index in range(2, 8):
                async with connect(fixture.endpoint, proxy=None, additional_headers=hdr):
                    await until(lambda: fixture.connections == index + 1)
                await until(lambda: fixture.active_connections == 0)
            async with connect(fixture.endpoint, proxy=None, additional_headers=hdr) as ws:
                await asyncio.wait_for(ws.wait_closed(), 1)
                self.assertEqual(ws.close_code, 1008)
            self.assertEqual(fixture.connections, 8)
            self.assertEqual(fixture.rejected, 2)

    def test_cli_requires_explicit_staging_and_interactive_terminal(self):
        for args, expected in (([], "--confirm-staging is required"),
                               (["--confirm-staging"], "An interactive terminal is required")):
            result = subprocess.run([sys.executable, str(FIXTURE_CLI), *args], stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, check=False, timeout=3)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(expected, result.stderr)
            self.assertNotIn("od_fixture_", result.stdout + result.stderr)

    async def test_cli_tty_only_token_and_timeout_close(self):
        spec = importlib.util.spec_from_file_location("fixture_cli_test", FIXTURE_CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        stdout, tty = io.StringIO(), io.StringIO()
        with patch.object(cli.secrets, "token_hex", return_value="a" * 64), redirect_stdout(stdout):
            await cli.staging(tty, ttl=.05)
        out = stdout.getvalue()
        self.assertEqual(tty.getvalue(), "Fixture-only API key: " + FIXTURE_KEY + "\n")
        self.assertNotIn(FIXTURE_KEY, out)
        self.assertIn("V04 fixture stopped", out)
        summary = json.loads(next(line.removeprefix("V04 fixture summary: ") for line in out.splitlines()
                                  if line.startswith("V04 fixture summary: ")))
        self.assertEqual(summary, {"authorized_connections": 0, "accepted_utterances": 0,
                                   "completed_utterances": 0, "cancelled_utterances": 0,
                                   "pcm_samples_sent": 0, "pcm_bytes_sent": 0,
                                   "rejected": 0, "active_connections": 0,
                                   "accepted_text_frames": 0, "accepted_text_chars": 0,
                                   "rejection_reasons": {}})
        base = next(line.removeprefix("Base URL: ") for line in out.splitlines()
                    if line.startswith("Base URL: "))
        with self.assertRaises(OSError):
            await connect(base.replace("http://", "ws://") + "/audio/speech/stream",
                          proxy=None, open_timeout=1)


    async def test_cli_cancellation_closes_active_stream_and_summarizes(self):
        spec = importlib.util.spec_from_file_location("fixture_cli_cancel_test", FIXTURE_CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        stdout, tty = io.StringIO(), io.StringIO()
        with patch.object(cli.secrets, "token_hex", return_value="a" * 64), redirect_stdout(stdout):
            task = asyncio.create_task(cli.staging(tty))
            try:
                await until(lambda: "Expires within" in stdout.getvalue())
                base = next(line.removeprefix("Base URL: ") for line in stdout.getvalue().splitlines()
                            if line.startswith("Base URL: "))
                env = {"OMNI_TTS_API_PROVIDER": "vllm", "OMNI_TTS_API_MODEL": STAGING_MODEL,
                       "OMNI_TTS_API_VOICE": "vivian", "OMNI_TTS_API_BASE_URL": base,
                       "OMNI_TTS_API_KEY": FIXTURE_KEY}
                profile, voice, language, instruct, *_ = settings_from_config(env)
                adapter = VllmTTS(profile, voice, language, instruct, {}, env=env)
                try:
                    await adapter.start()
                    await adapter.append_text("secret-like-test-data-not-real")
                    await adapter.finish()
                    async with asyncio.timeout(2):
                        stream = adapter.receive_audio()
                        first = await anext(stream)
                        await stream.aclose()
                    self.assertEqual(len(first), 960)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    with self.assertRaises(ConnectionClosed):
                        async with asyncio.timeout(1):
                            while True:
                                await adapter.ws.recv()
                finally:
                    await adapter.cancel()
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        out = stdout.getvalue()
        self.assertNotIn(FIXTURE_KEY, out)
        self.assertNotIn("secret-like-test-data-not-real", out)
        self.assertEqual(tty.getvalue(), "Fixture-only API key: " + FIXTURE_KEY + "\n")
        summary = json.loads(next(line.removeprefix("V04 fixture summary: ") for line in out.splitlines()
                                  if line.startswith("V04 fixture summary: ")))
        self.assertEqual(summary["authorized_connections"], 1)
        self.assertEqual(summary["accepted_utterances"], 1)
        self.assertEqual(summary["completed_utterances"], 0)
        self.assertEqual(summary["cancelled_utterances"], 1)
        self.assertEqual(summary["active_connections"], 0)
        self.assertGreaterEqual(summary["pcm_bytes_sent"], 960)
        self.assertEqual(summary["pcm_samples_sent"] * 2, summary["pcm_bytes_sent"])
        self.assertIn("V04 fixture stopped", out)
