import asyncio
import base64
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import uvicorn
from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import serve

from omniduplex_native.api_tts import ADAPTERS, ResponseTTS, TTSError, settings_from_config
from omniduplex_native.api_tts_profile import (
    SpeechUpdate, parameter_rules, provider_catalog, resolve_parameters, voice_profile,
)
from omniduplex_native.api_tts_routes import PATH, TTSResolver
from omniduplex_native.api_tts_transport import TTSStageTransport
from omniduplex_native.api_tts_worker import create_app, main


class WorkerStartupTest(unittest.TestCase):
    def test_worker_starts_with_only_resolver_configuration(self):
        endpoint = f"http://127.0.0.1:18145{PATH}"
        with (tempfile.TemporaryDirectory() as directory,
              patch.dict(os.environ, {"OMNI_TTS_API_RESOLVE_URL": endpoint,
                                      "OMNI_TTS_API_RESOLVE_TOKEN": "a" * 32}, clear=True),
              patch("sys.argv", ["api_tts_worker"]),
              patch("omniduplex_native.api_tts_worker.SOCKET_PATH", str(Path(directory) / "tts.sock")),
              patch("omniduplex_native.api_tts_worker.create_app", wraps=create_app) as build_app,
              patch.object(uvicorn, "run") as run):
            main()
        run.assert_called_once()
        resolver, = build_app.call_args.args
        self.assertIsInstance(resolver, TTSResolver)
        self.assertEqual(resolver.endpoint, endpoint)

    def test_static_provider_settings_cannot_start_worker(self):
        with (patch.dict(os.environ, {"OMNI_TTS_API_PROVIDER": "qwen_audio",
                                      "OMNI_TTS_API_MODEL": "qwen-audio-3.1-tts-flash",
                                      "OMNI_TTS_API_KEY": "legacy-key"}, clear=True),
              patch("sys.argv", ["api_tts_worker"]),
              self.assertRaisesRegex(SystemExit, "OMNI_TTS_API_RESOLVE_URL and OMNI_TTS_API_RESOLVE_TOKEN")):
            main()


class WorkerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.received = []
        self.provider_closed = asyncio.Event()
        self.provider = await serve(self.synthesize, "127.0.0.1", 0)
        self.addAsyncCleanup(self.provider.wait_closed)
        self.addCleanup(self.provider.close)
        self.port = self.provider.sockets[0].getsockname()[1]
        self.directory = tempfile.TemporaryDirectory(prefix="od-tts-")
        self.addCleanup(self.directory.cleanup)
        self.path = str(Path(self.directory.name) / "api.sock")
        self.env = {"OMNI_TTS_API_PROVIDER": "vllm", "OMNI_TTS_API_MODEL": "test-model",
                    "OMNI_TTS_API_VOICE": "Vivian",
                    "OMNI_TTS_API_BASE_URL": f"http://127.0.0.1:{self.port}/v1"}

    async def synthesize(self, socket):
        self.provider_authorization = socket.request.headers.get("Authorization")
        config = json.loads(await socket.recv())
        self.assertEqual(config["model_input_mode"], "incremental")
        await socket.send(json.dumps({"type": "audio.start", "format": "pcm"}))
        try:
            async for raw in socket:
                event = json.loads(raw)
                if event["type"] == "input.text":
                    self.received.append(event["text"])
                    await socket.send(b"\x01")
                    await socket.send(b"\x00")
                else:
                    await socket.send(json.dumps({"type": "session.done", "total_sentences": 1}))
                    return
        finally:
            self.provider_closed.set()

    async def shutdown(self, server, task, transport):
        await transport.aclose()
        server.should_exit = True
        await asyncio.wait_for(task, 3)
        self.provider.close()
        await self.provider.wait_closed()

    async def start_worker(self, *, endpoint=None, resolver=None, **settings):
        env = {**self.env, **settings}
        profile, *options = settings_from_config(env)
        if endpoint:
            profile = replace(profile, endpoint=endpoint)
        self.route = {"route": "odt_" + "a" * 60, "connection_ref": "tts:model", "model_id": profile.model}
        if resolver is None:
            resolver = AsyncMock()
            resolver.select.return_value = ((profile, *options), env, [options[0]])
        app = create_app(resolver, max_concurrent=2)
        server = uvicorn.Server(uvicorn.Config(app, uds=self.path, log_level="critical"))
        task = asyncio.create_task(server.serve())
        transport = TTSStageTransport(self.path)
        self.addAsyncCleanup(self.shutdown, server, task, transport)
        async with asyncio.timeout(3):
            while not server.started:
                await asyncio.sleep(0.01)
        return transport

    async def add_request(self, transport, request_id, session, update):
        await transport.add_request_async(request_id, session, replace(update, route=update.route or self.route))

    async def event(self, transport):
        return await asyncio.wait_for(transport.get_output_async(), 3)

    async def test_audio_before_eof_and_final_flush(self):
        tts = await self.start_worker()
        await self.add_request(tts, "turn", "session", SpeechUpdate("turn", "无标点"))
        self.assertEqual((await self.event(tts)).output.pcm, b"\x01\x00")
        await tts.append_text_async(SpeechUpdate("turn", "继续"))
        self.assertEqual((await self.event(tts)).output.pcm, b"\x01\x00")
        await tts.append_text_async(SpeechUpdate("turn", "尾巴", True))
        self.assertEqual((await self.event(tts)).output.pcm, b"\x01\x00")
        self.assertEqual((await self.event(tts)).output.finish_reason, "stop")
        self.assertEqual(self.received, ["无标点", "继续", "尾巴"])

    async def test_cancel_fences_queued_pcm_and_releases_worker(self):
        tts = await self.start_worker()
        await self.add_request(tts, "turn", "session", SpeechUpdate("turn", "取消"))
        async with asyncio.timeout(3):
            while not tts.outputs_queue.qsize():
                await asyncio.sleep(0.01)
        await tts.abort_requests_async(["turn"])
        await asyncio.wait_for(self.provider_closed.wait(), 3)
        await self.add_request(tts, "another", "session", SpeechUpdate("another", "新响应", True))
        self.assertEqual((await self.event(tts)).request_id, "another")
        self.assertEqual((await self.event(tts)).output.finish_reason, "stop")
        async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=self.path)) as client:
            response = await client.get("http://tts-api/status")
            self.assertEqual(response.json()["accepted"], 2)

    async def test_managed_worker_uses_resolved_voice_directory(self):
        route = {"route": "odt_" + "a" * 60, "connection_ref": "tts:model", "model_id": "managed"}
        env = {**self.env, "OMNI_TTS_API_MODEL": "managed", "OMNI_TTS_API_KEY": "resolved-key"}
        resolver = AsyncMock()
        resolver.select.return_value = (settings_from_config(env), env, ["Vivian", "account-voice"])
        tts = await self.start_worker(resolver=resolver)
        await self.add_request(tts, "managed", "session", SpeechUpdate(
            "managed", "测试", True, {"voice":"account-voice", "language":"English"}, route))
        self.assertEqual((await self.event(tts)).output.pcm, b"\x01\x00")
        self.assertEqual((await self.event(tts)).output.finish_reason, "stop")
        self.assertEqual(resolver.select.await_args.args[0], route)
        self.assertEqual(self.provider_authorization, "Bearer resolved-key")

    async def test_requires_application_binding(self):
        resolver = AsyncMock()
        await self.start_worker(resolver=resolver)
        async with unix_connect(self.path, uri="ws://tts-api/synthesize") as socket:
            await socket.send(json.dumps({"text": "测试", "done": True, "session": "unbound"}))
            self.assertEqual(json.loads(await socket.recv()), {"error": "API TTS requires an application model binding"})
        resolver.select.assert_not_awaited()

    async def test_sentence_mode_holds_short_fragment(self):
        tts = await self.start_worker(OMNI_TTS_API_INPUT_MODE="sentence")
        await self.add_request(tts, "turn", "session", SpeechUpdate("turn", "先等一下"))
        with self.assertRaises(TimeoutError):
            await asyncio.wait_for(tts.get_output_async(), 0.15)
        await tts.append_text_async(SpeechUpdate("turn", "。后续"))
        self.assertEqual((await self.event(tts)).output.pcm, b"\x01\x00")
        await tts.append_text_async(SpeechUpdate("turn", "", True))
        self.assertEqual((await self.event(tts)).output.pcm, b"\x01\x00")
        self.assertEqual((await self.event(tts)).output.finish_reason, "stop")
        self.assertEqual(self.received, ["先等一下。", "后续"])

    async def test_xfyun_x6_worker_waits_for_text_eof_and_streams_pcm(self):
        frames = []
        input_received = asyncio.Event()

        async def provider(ws):
            frames.append(json.loads(await ws.recv()))
            input_received.set()
            for status, pcm in ((1, b"\x01\x00"), (2, b"\x02\x00")):
                await ws.send(json.dumps({"header": {"sid": "response", "code": 0, "status": status},
                                          "payload": {"audio": {"audio": base64.b64encode(pcm).decode()}}}))

        async with serve(provider, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            tts = await self.start_worker(endpoint=f"ws://127.0.0.1:{port}",
                OMNI_TTS_API_PROVIDER="xfyun_clone", OMNI_TTS_API_MODEL="x6_clone",
                OMNI_TTS_API_VOICE="clone-id", OMNI_TTS_API_KEY="fake-key",
                OMNI_TTS_API_SECRET="fake-secret", OMNI_TTS_API_APP_ID="app")
            await self.add_request(tts, "turn", "session", SpeechUpdate("turn", "第一句。"))
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(input_received.wait(), 0.15)
            await tts.append_text_async(SpeechUpdate("turn", "第二句。", True))
            self.assertEqual((await self.event(tts)).output.pcm, b"\x01\x00")
            self.assertEqual((await self.event(tts)).output.pcm, b"\x02\x00")
            self.assertEqual((await self.event(tts)).output.finish_reason, "stop")
        frame, = frames
        self.assertEqual(frame["header"]["status"], 2)
        self.assertEqual(base64.b64decode(frame["payload"]["text"]["text"]).decode(), "第一句。第二句。")

    async def test_qianwen_v4_incremental_sentence_first_pcm_and_tail(self):
        await self._audio4_incremental("cn-beijing.maas.qianwenaiapi.com")

    async def test_bailian_v4_incremental_sentence_first_pcm_and_tail(self):
        await self._audio4_incremental("ws-example.cn-beijing.maas.aliyuncs.com")

    async def test_dashscope_legacy_v4_incremental_sentence_first_pcm_and_tail(self):
        await self._audio4_incremental("dashscope.aliyuncs.com")

    async def _audio4_incremental(self, host):
        chunks, connections, tasks = [], [], []
        first = asyncio.Event()

        async def provider(ws):
            connections.append(ws)
            self.assertEqual(ws.request.headers["Authorization"], "Bearer fixture")
            async for raw in ws:
                event = json.loads(raw)
                header, payload = event["header"], event["payload"]
                self.assertEqual(header["streaming"], "duplex")
                if header["action"] == "run-task":
                    task = header["task_id"]
                    tasks.append(task)
                    self.assertEqual(payload["model"], "qwen-audio-4-tts")
                    self.assertEqual(payload["parameters"], {
                        "voice":"longanhuan_v4", "language_hints":["zh-sh"], "instruction":"自然播报",
                        "volume":0, "rate":1.15, "pitch":1.0, "sample_rate":24000, "format":"pcm",
                        "text_type":"PlainText", "enable_ssml":False})
                    await ws.send(json.dumps({"header":{"task_id":task, "event":"task-started"}}))
                else:
                    self.assertEqual(header["task_id"], task)
                    if header["action"] == "continue-task":
                        chunks.append(payload["input"]["text"])
                        first.set()
                        if chunks[-1].endswith("。"):
                            await ws.send(b"\x01\x00")
                    else:
                        self.assertEqual(header["action"], "finish-task")
                        await ws.send(b"\x02\x00")
                        await ws.send(json.dumps({"header":{"task_id":task, "event":"task-finished"}}))

        async with serve(provider, "127.0.0.1", 0) as server:
            tts = await self.start_worker(
                OMNI_TTS_API_PROVIDER="qwen_audio", OMNI_TTS_API_MODEL="qwen-audio-4-tts",
                OMNI_TTS_API_ENDPOINT=f"wss://{host}/api-ws/v1/inference",
                OMNI_TTS_API_KEY="fixture", OMNI_TTS_API_VOICE="longanhuan_v4",
                OMNI_TTS_API_PARAMETERS='{"language":"zh-sh","instructions":"自然播报","volume":0,"rate":1.15}',
                endpoint=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}")
            await self.add_request(tts, "r", "s", SpeechUpdate("r", "第一"))
            await asyncio.wait_for(first.wait(), 2)
            await tts.append_text_async(SpeechUpdate("r", "句。"))
            self.assertEqual((await self.event(tts)).output.pcm, b"\x01\x00")
            await tts.append_text_async(SpeechUpdate("r", "短尾", True))
            self.assertEqual((await self.event(tts)).output.pcm, b"\x02\x00")
            self.assertEqual((await self.event(tts)).output.finish_reason, "stop")
            self.assertEqual(chunks, ["第一", "句。", "短尾"])
            await self.add_request(tts, "r2", "s", SpeechUpdate("r2", "继续", True))
            self.assertEqual((await self.event(tts)).output.pcm, b"\x02\x00")
            self.assertEqual((await self.event(tts)).output.finish_reason, "stop")
            self.assertEqual(len(connections), 1)
            self.assertEqual(len(set(tasks)), 2)

    async def test_dashscope_reuses_only_within_same_realtime_session(self):
        tasks = []

        async def provider(ws):
            identity = object()
            async for raw in ws:
                frame = json.loads(raw)
                header = frame["header"]
                task_id = header["task_id"]
                action = header["action"]
                if action == "run-task":
                    tasks.append((identity, task_id, frame["payload"]["parameters"]))
                    await ws.send(json.dumps({"header": {"task_id": task_id, "event": "task-started"}}))
                elif action == "finish-task":
                    await ws.send(json.dumps({"header": {"task_id": task_id, "event": "task-finished"}}))
                else:
                    await ws.send(b"\x01\x00")

        async with serve(provider, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            tts = await self.start_worker(OMNI_TTS_API_PROVIDER="qwen_audio", OMNI_TTS_API_KEY="fake-key",
                                          OMNI_TTS_API_MODEL="qwen-audio-3.1-tts-flash",
                                          OMNI_TTS_API_PARAMETERS='{"language":"zh","volume":40,"instructions":"平稳播报"}',
                                          endpoint=f"ws://127.0.0.1:{port}")
            async with unix_connect(self.path, uri="ws://tts-api/synthesize") as socket:
                await socket.send(json.dumps({"text": "测试", "done": True, "session": "session-a",
                                              "route": self.route,
                                              "parameters": {"volume": 0, "pitch": 1.2, "instructions": ""}}))
                self.assertEqual(await socket.recv(), b"\x01\x00")
                self.assertTrue(json.loads(await socket.recv())["done"])
            for rid, session in (("turn-2", "session-a"), ("turn-3", "session-b")):
                await self.add_request(tts, rid, session, SpeechUpdate(rid, "测试", True))
                self.assertEqual((await self.event(tts)).output.pcm, b"\x01\x00")
                self.assertEqual((await self.event(tts)).output.finish_reason, "stop")
        self.assertEqual(len({task_id for _, task_id, _ in tasks}), 3)
        self.assertIs(tasks[0][0], tasks[1][0])
        self.assertIsNot(tasks[0][0], tasks[2][0])
        self.assertEqual([params["volume"] for _, _, params in tasks], [0, 40, 40])
        self.assertEqual([params["pitch"] for _, _, params in tasks], [1.2, 1, 1])
        self.assertEqual(tasks[0][2]["language_hints"], ["zh"])
        self.assertNotIn("instruction", tasks[0][2])
        self.assertEqual([params["instruction"] for _, _, params in tasks[1:]], ["平稳播报", "平稳播报"])


class FakeAdapter:
    def __init__(self, failure=None):
        self.profile = type("Profile", (), {"timeout": 2})()
        self.text = []
        self.first = asyncio.Event()
        self.finished = asyncio.Event()
        self.failure = failure

    async def start(self):
        pass

    async def append_text(self, text):
        self.text.append(text)
        self.first.set()

    async def finish(self):
        self.finished.set()

    async def cancel(self):
        pass

    release = cancel

    async def receive_audio(self):
        await self.first.wait()
        if self.failure == "before":
            raise TTSError("test failure")
        yield b"\x01\x00"
        if self.failure == "after":
            raise TTSError("test failure")
        await self.finished.wait()


class SpokenInputTest(unittest.IsolatedAsyncioTestCase):
    async def test_first_delta_and_emoji_tail_for_every_provider(self):
        for name in ADAPTERS:
            with self.subTest(provider=name):
                adapter = FakeAdapter()
                adapter.profile.name = name
                response = ResponseTTS(adapter)
                response.start(audio=AsyncMock(), metric=AsyncMock())
                await response.append_text("喝茶。")
                # No next delta or EOF has been produced yet.
                await asyncio.wait_for(adapter.first.wait(), 1)
                self.assertEqual(adapter.text, ["喝茶。"])
                for part in (" ", "🌳", "☕", "👩", "🏽", "\u200d", "💻", "🇨", "🇳"):
                    await response.append_text(part)
                await response.send_eof()
                await response.worker
                self.assertEqual(adapter.text, ["喝茶。"])
                self.assertTrue(adapter.finished.is_set())

    async def test_empty_speech_skips_connection_and_finishes(self):
        adapter = FakeAdapter()
        adapter.start = AsyncMock()
        response = ResponseTTS(adapter)
        response.start(audio=AsyncMock(), metric=AsyncMock())
        await response.append_text("🌳☕ 👨‍👩‍👧‍👦\n|价格|\n|---|\n|5|\n```py\n代码\n```")
        await response.send_eof()
        await response.worker
        adapter.start.assert_not_called()
        self.assertFalse(adapter.finished.is_set())

    async def test_rich_input_is_projected_for_every_provider(self):
        for name in ADAPTERS:
            adapter = FakeAdapter()
            adapter.profile.name = name
            response = ResponseTTS(adapter)
            response.start(audio=AsyncMock(), metric=AsyncMock())
            for text in ("<p>**你", "好**☕", "[主页](", "https://example.org)</p>",
                         "<table><tr><td>不要读</td></tr></table>", "\n|价格|\n|---|\n|5|",
                         "\n```py\n代码\n```\n正文"):
                await response.append_text(text)
            await response.send_eof()
            await response.worker
            self.assertEqual("".join(adapter.text), "你好主页\n正文")


class ReplayTest(unittest.IsolatedAsyncioTestCase):
    async def test_failover_only_before_audio(self):
        for position in ("before", "after"):
            first, fallback = FakeAdapter(position), FakeAdapter()
            audio = []

            async def emit(pcm):
                audio.append(pcm)

            async def metric(name, **fields):
                pass

            response = ResponseTTS(first, fallback)
            response.start(audio=emit, metric=metric)
            await response.append_text("首段")
            await response.append_text("尾段")
            await response.send_eof()
            if position == "after":
                with self.assertRaises(TTSError):
                    await response.worker
                self.assertEqual(fallback.text, [])
            else:
                await response.worker
                self.assertEqual(fallback.text, ["首段", "尾段"])
            self.assertEqual(audio, [b"\x01\x00"])


class ProviderProtocolTest(unittest.IsolatedAsyncioTestCase):
    def xfyun_env(self, version):
        return {"OMNI_TTS_API_PROVIDER": "xfyun_clone", "OMNI_TTS_API_MODEL": version,
                "OMNI_TTS_API_VOICE": "clone-id", "OMNI_TTS_API_KEY": "fake-key",
                "OMNI_TTS_API_SECRET": "fake-secret", "OMNI_TTS_API_APP_ID": "app"}

    async def test_xfyun_incremental_frame_order(self):
        env = self.xfyun_env("x5_clone")
        profile, voice, language, instruct, mode, _ = settings_from_config(env)
        self.assertTrue(profile.streaming_input)
        self.assertEqual(mode, "delta")
        adapter = ADAPTERS[profile.name](profile, voice, language, instruct, {}, env=env)
        provider = AsyncMock()
        with patch("omniduplex_native.api_tts.connect", new=AsyncMock(return_value=provider)):
            await adapter.start()
            await adapter.append_text("无标点")
            await adapter.append_text("继续")
            self.assertEqual(provider.send.await_count, 2)
            await adapter.finish()
            await adapter.cancel()
        frames = [json.loads(call.args[0]) for call in provider.send.await_args_list]
        self.assertEqual([f["header"]["status"] for f in frames], [0, 1, 2])
        self.assertEqual([f["payload"]["text"]["status"] for f in frames], [0, 1, 2])
        self.assertEqual([f["payload"]["text"]["seq"] for f in frames], [0, 1, 2])
        self.assertEqual(frames[0]["parameter"]["tts"]["vcn"], "x5_clone")
        self.assertEqual(frames[0]["parameter"]["tts"]["LanguageID"], 0)
        self.assertEqual(base64.b64decode(frames[0]["payload"]["text"]["text"]).decode(), "无标点")
        self.assertEqual(frames[-1]["payload"]["text"]["text"], "")
        provider.close.assert_awaited_once()

    async def test_xfyun_x6_sends_one_final_frame(self):
        env = self.xfyun_env("x6_clone")
        env["OMNI_TTS_API_LANGUAGE"] = "Cantonese"
        profile, voice, language, instruct, mode, _ = settings_from_config(env)
        self.assertFalse(profile.streaming_input)
        self.assertTrue(profile.streaming_output)
        self.assertEqual(mode, "complete")
        for invalid in ("delta", "sentence"):
            with self.assertRaisesRegex(ValueError, "Invalid API TTS input mode"):
                settings_from_config({**env, "OMNI_TTS_API_INPUT_MODE": invalid})
        adapter = ADAPTERS[profile.name](profile, voice, language, instruct, {}, env=env)
        provider = AsyncMock()
        with patch("omniduplex_native.api_tts.connect", new=AsyncMock(return_value=provider)):
            await adapter.start()
            await adapter.append_text("无标点")
            await adapter.append_text("继续")
            provider.send.assert_not_awaited()
            await adapter.finish()
            await adapter.cancel()
        provider.send.assert_awaited_once()
        frame = json.loads(provider.send.await_args.args[0])
        text = frame["payload"]["text"]
        self.assertEqual((frame["header"]["status"], text["status"], text["seq"]), (2, 2, 0))
        self.assertEqual(frame["parameter"]["tts"]["vcn"], "x6_clone")
        self.assertEqual(frame["parameter"]["tts"]["languageID"], 8)
        self.assertEqual(base64.b64decode(text["text"]).decode(), "无标点继续")
        provider.close.assert_awaited_once()

    async def test_xfyun_x6_enforces_encoded_limit_before_sending(self):
        env = self.xfyun_env("x6_clone")
        profile, voice, language, instruct, *_ = settings_from_config(env)
        adapter = ADAPTERS[profile.name](profile, voice, language, instruct, {}, env=env)
        provider = AsyncMock()
        with patch("omniduplex_native.api_tts.connect", new=AsyncMock(return_value=provider)):
            await adapter.start()
            await adapter.append_text("字" * 2000)
            with self.assertRaisesRegex(TTSError, "exceeds text limit"):
                await adapter.append_text("字")
            provider.send.assert_not_awaited()
            await adapter.cancel()


class CatalogTest(unittest.TestCase):
    def test_native_and_vllm_customvoice_use_same_pretrained_voices(self):
        model = "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
        local = voice_profile("native_qwen3_tts", model)
        self.assertEqual(set(local["voices"]), {
            "vivian", "serena", "uncle_fu", "dylan", "eric", "ryan", "aiden", "ono_anna", "sohee",
        })
        self.assertEqual(local["default_voice"], "vivian")
        self.assertEqual(local, voice_profile("vllm", model))
        for provider in ("native_qwen3_tts", "vllm"):
            rules = parameter_rules(provider, model, "vivian")
            self.assertEqual(set(rules), {"language", "instructions"})
            self.assertEqual(rules["language"]["default"], "Chinese")

    def test_parameters_are_validated_for_the_model_and_voice(self):
        for provider, model, voice, fields in (
            ("minimax", "speech-2.8-turbo", "female-shaonv", {"volume": 0}),
            ("minimax", "speech-2.8-turbo", "female-shaonv", {"emotion": "whisper"}),
            ("qwen_realtime", "qwen3-tts-flash-realtime", "Cherry", {"pitch": float("nan")}),
            ("xfyun_clone", "x5_clone", "clone", {"english_reading": False}),
            ("cosyvoice", "cosyvoice-v2", "longyingxiao", {"markdown": True}),
            ("volcengine", "seed-icl-2.0", "zh_female_xiaohe_uranus_bigtts", {"dialect": "sichuan"}),
            ("volcengine", "seed-icl-2.0", "zh_female_vv_uranus_bigtts", {"dialect": "sichuan", "language": "ja"}),
        ):
            with self.subTest(provider=provider, fields=fields), self.assertRaises(ValueError):
                resolve_parameters(provider, model, voice, fields)
        self.assertEqual(resolve_parameters("minimax", "speech-2.6-turbo", "female-shaonv",
                                            {"emotion": "whisper"})["emotion"], "whisper")

    def test_system_voice_profiles_preserve_ids_and_have_valid_defaults(self):
        for provider, entry in provider_catalog().items():
            for model, profile in entry["models"].items():
                with self.subTest(provider=provider, model=model):
                    voices = profile["voices"]
                    self.assertEqual(len(voices), len(set(voices)))
                    if profile["voice_source"] == "system":
                        self.assertIn(profile["default_voice"], voices)
                    else:
                        self.assertEqual(profile["voice_source"], "account")
                        self.assertFalse(voices)
                        self.assertNotIn("default_voice", profile)
        qwen = voice_profile("qwen_realtime", "qwen3-tts-flash-realtime")
        self.assertIn("Eldric Sage", qwen["voices"])
        mini = voice_profile("minimax", "speech-2.8-turbo")
        self.assertIn("Chinese (Mandarin)_Gentle_Youth", mini["voices"])

    def test_worker_uses_model_default_but_accepts_explicit_account_voice(self):
        env = {"OMNI_TTS_API_PROVIDER": "qwen_audio", "OMNI_TTS_API_MODEL": "qwen-audio-3.1-tts-flash",
               "OMNI_TTS_API_KEY": "fake-key"}
        _, voice, _, _, _, fallback = settings_from_config(env)
        self.assertEqual(voice, "longanhuan_v3.1")
        self.assertIsNone(fallback)
        self.assertEqual(settings_from_config({**env, "OMNI_TTS_API_VOICE": "custom-voice-id"})[1], "custom-voice-id")
        clone = {**env, "OMNI_TTS_API_PROVIDER": "xfyun_clone", "OMNI_TTS_API_MODEL": "x5_clone",
                 "OMNI_TTS_API_APP_ID": "app", "OMNI_TTS_API_SECRET": "secret"}
        with self.assertRaisesRegex(ValueError, "OMNI_TTS_API_VOICE"):
            settings_from_config(clone)
        self.assertEqual(settings_from_config({**clone, "OMNI_TTS_API_VOICE": "account-voice"})[1], "account-voice")

    def test_retired_http_adapters_and_fallback_are_rejected(self):
        for provider in ("openai", "vllm_http"):
            self.assertNotIn(provider, ADAPTERS)
            self.assertNotIn(provider, provider_catalog())
            with self.assertRaisesRegex(ValueError, "Unknown TTS provider"):
                settings_from_config({"OMNI_TTS_API_PROVIDER": provider,
                                      "OMNI_TTS_API_MODEL": "fixture"})
        with self.assertRaisesRegex(ValueError, "HTTP TTS fallback has been retired"):
            settings_from_config({"OMNI_TTS_API_PROVIDER": "qwen_audio",
                                  "OMNI_TTS_API_MODEL": "qwen-audio-3.1-tts-flash",
                                  "OMNI_TTS_API_KEY": "fixture",
                                  "OMNI_TTS_API_FALLBACK_BASE_URL": "http://127.0.0.1:8000/v1"})

    def test_all_profiles_load_and_keep_credentials_out_of_profile(self):
        common = {"OMNI_TTS_API_KEY": "fake-key", "OMNI_TTS_API_APP_ID": "app",
                  "OMNI_TTS_API_SECRET": "secret-value", "OMNI_TTS_API_VOICE": "voice",
                  "OMNI_TTS_API_BASE_URL": "http://127.0.0.1:8000/v1"}
        for name in ADAPTERS:
            with self.subTest(name=name):
                model = "x5_clone" if name == "xfyun_clone" else "model"
                env = dict(common, OMNI_TTS_API_PROVIDER=name, OMNI_TTS_API_MODEL=model)
                if name == "volcengine":
                    env["OMNI_TTS_API_MODEL"] = "seed-icl-2.0"
                if name == "volcengine_seed3":
                    env["OMNI_TTS_API_MODEL"] = "doubao-seed-tts-3.0"
                    env.pop("OMNI_TTS_API_APP_ID")
                profile, *_, mode, fallback = settings_from_config(env)
                self.assertNotIn("fake-key", repr(profile))
                self.assertIsNone(fallback)
                if not profile.streaming_input:
                    self.assertEqual(mode, "complete")

    def test_head_configuration_adds_api_tts_and_preserves_native_tts(self):
        import yaml
        from omniduplex_native.api_profile import prepare_profile

        root = Path(__file__).resolve().parents[1]
        config = yaml.safe_load((root / "deploy/native/cascade_judge_9b.yaml").read_text())
        native_stages = [dict(stage) for stage in config["stages"]]
        argv = ["serve", "--deploy-config", "original.yaml", "--stage-id", "none"]
        with patch.dict(os.environ, OMNI_TTS_API_ENABLED="1"):
            directory = prepare_profile(config, argv)
            with directory:
                result = yaml.safe_load(Path(argv[2]).read_text())
                self.assertEqual([stage["stage_id"] for stage in result["stages"]], list(range(6)))
                self.assertEqual(result["stages"][:5], native_stages)
                self.assertFalse(result["stages"][5]["async_chunk"])
                self.assertTrue(result["async_chunk"])
                self.assertIn("connectors", result)
                self.assertTrue(os.environ.get("OMNIDUPLEX_INTERNAL_TTS_STAGE"))
