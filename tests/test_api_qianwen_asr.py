"""Qianwen AI Platform protocol fixtures. Only the upstream address is replaced."""
import asyncio
import json
import struct
import tempfile
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

import uvicorn
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed, InvalidStatus

from omniduplex_native.api_asr import ASRConfig, ApiASRProtocolError
from omniduplex_native.api_asr_connections import ASRSessionConnections, session_scope
from omniduplex_native.api_asr_preconnect import prepare
from omniduplex_native.api_asr_protocol import stream, SUBCOMMIT
from omniduplex_native.api_asr_routes import asr_descriptor
from omniduplex_native.api_asr_worker import RemoteASRStream, create_app
from omniduplex_native.qianwen_asr import Sentences
from omniduplex_native.qianwen_api import AudioConnect

BASE = "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1"
MODEL = "qwen-audio-4-asr-streaming"
PARAMS = {"keep_dialect": True, "max_sentence_silence": 450, "disfluency_removal_enabled": False}
ROUTE = {"route": "oda_" + "1"*60, "connection_ref": "asr:fixture", "model_id": MODEL, "parameters": PARAMS}


class QianwenASR(IsolatedAsyncioTestCase):
    def test_scope_and_parameters(self):
        self.assertEqual(asr_descriptor(ROUTE), ROUTE)
        for params in ({"max_sentence_silence": n} for n in (199, 6001, 300.0, False, "500")):
            with self.assertRaises(ValueError):
                asr_descriptor(dict(ROUTE, parameters=params))
        for params in ({"vad_model": "near_meeting_16k"}, {"intermediate_result_enabled": False},
                       {"turn_detection": True}, {"keep_dialect": 1}, {"delay": "high"}):
            with self.assertRaises(ValueError):
                ASRConfig("qwen", BASE, MODEL, "key", params)
        for root in (BASE.replace("cn-beijing", "ap-southeast-1"), BASE.replace(".com/", ".com.example/"),
                     "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
                     "https://ws-test.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
                     "https://ws-test.cn-beijing.maas.aliyuncs.com.example/compatible-mode/v1",
                     "https://example.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
                     "https://dashscope.aliyuncs.com:8080/compatible-mode/v1"):
            with self.assertRaises(ValueError):
                ASRConfig("qwen", root, MODEL, "key")

    async def test_authenticated_upgrade_does_not_follow_redirects(self):
        requests = []
        def redirect(connection, request):
            requests.append(request.path)
            response = connection.respond(302, "redirect")
            response.headers["Location"] = "/other"
            return response
        async with serve(AsyncMock(), "127.0.0.1", 0, process_request=redirect) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/speech"
            with self.assertRaises(InvalidStatus):
                await AudioConnect(url, additional_headers={"Authorization":"Bearer fixture"}, proxy=None)
        self.assertEqual(requests, ["/speech"])

    def test_missing_revised_and_duplicate_sentences(self):
        state = Sentences()
        self.assertEqual(state.finish(), "")
        def update(i, text, final=True):
            state.update({"output": {"sentence": {"sentence_id": i, "text": text, "sentence_end": final}}})
        update(2, "world")
        with self.assertRaises(ApiASRProtocolError):
            state.finish()
        update(1, "hello", False)
        with self.assertRaises(ApiASRProtocolError):
            state.finish()
        update(1, "hello")
        update(1, "hello")
        update(1, "old", False)
        self.assertEqual(state.finish(), "hello world")
        with self.assertRaises(ApiASRProtocolError):
            update(1, "conflict")

    async def test_failed_task_redacts_provider_payload(self):
        for code, expected in (("Throttling", "Throttling"), ("private-data", "task_failed")):
            async def provider(ws):
                request = json.loads(await ws.recv())
                await ws.send(json.dumps({"header": {"event": "task-failed",
                    "task_id": request["header"]["task_id"], "error_code": code,
                    "error_message": "private-data"}}))
            async with serve(provider, "127.0.0.1", 0) as server:
                def connector(uri, **kw):
                    return connect(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}", **kw)
                config = ASRConfig("qwen", BASE, MODEL, "fixture", PARAMS)
                with self.assertRaises(ApiASRProtocolError) as caught:
                    await stream(config, None, AsyncMock(), connector=connector)
                self.assertEqual(caught.exception.provider_code, expected)
                self.assertNotIn("private-data", str(caught.exception))

    async def test_duplex_preconnect_reuse_cancel_and_stale_event(self):
        connections, tasks, audio = [], [], []
        mode = "normal"
        async def handle(ws):
            connections.append(ws)
            async def emit(kind, sentence=None, task=None):
                await ws.send(json.dumps({"header": {"task_id": task or task_id, "event": kind},
                                          "payload": {"output": {"sentence": sentence}}}))
            async def result(i, text, final=False):
                await emit("result-generated", {"sentence_id": i, "text": text, "sentence_end": final})
            try:
                async for message in ws:
                    request = json.loads(message)
                    task_id = request["header"]["task_id"]
                    tasks.append(request)
                    if mode == "stale":
                        await emit("task-started", task=tasks[0]["header"]["task_id"])
                        continue
                    await emit("task-started")
                    audio.append(await ws.recv())
                    await emit("result-generated", {"heartbeat": True})
                    await result(1, "初")
                    await result(1, "第一句。", True)
                    audio.append(await ws.recv())
                    finish = json.loads(await ws.recv())
                    self.assertEqual(finish["header"], dict(request["header"], action="finish-task"))
                    await result(2, "尾")
                    await result(2, "尾音", True)
                    await emit("task-finished")
            except ConnectionClosed:
                pass

        async with serve(handle, "127.0.0.1", 0) as server:
            def connector(url, **kwargs):
                self.assertEqual(url, "wss://cn-beijing.maas.qianwenaiapi.com/api-ws/v1/inference")
                self.assertEqual(kwargs["additional_headers"], {"Authorization": "Bearer fixture"})
                return connect(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}", **kwargs)
            config = ASRConfig("qwen", BASE, MODEL, "fixture", PARAMS)
            resolver = SimpleNamespace(select=AsyncMock(return_value=config))
            pool = ASRSessionConnections(max_idle=2)
            status = await pool.preconnect("a", lambda: prepare(resolver, ROUTE, connector),
                                           limit=2, active_count=lambda: 0)
            self.assertEqual(status, "ready")
            self.assertEqual(tasks, [])
            async def turn():
                selected = await resolver.select(ROUTE)
                lease = pool.begin("a", session_scope(ROUTE, selected))
                await pool.take(lease)
                snapshots = []
                ready = asyncio.Event()
                async def partial(text):
                    snapshots.append(text)
                    if text == "第一句。":
                        ready.set()
                async def frames():
                    yield struct.pack("<320f", *([.5]*320))
                    await ready.wait()  # input still open, previous sentence already complete
                    if mode == "cancel":
                        raise asyncio.CancelledError
                    yield SUBCOMMIT
                    yield struct.pack("<f", -.5)
                success = False
                try:
                    async with asyncio.timeout(3):
                        final = await stream(selected, frames(), partial, connector=connector, lease=lease)
                    self.assertEqual(snapshots, ["初", "第一句。", "第一句。尾", "第一句。尾音"])
                    self.assertEqual(final, "第一句。尾音")
                    success = True
                finally:
                    await pool.finish(lease, success)
            await turn()
            await turn()
            self.assertEqual(len(connections), 1)
            self.assertEqual(audio, [struct.pack("<h", 16384)*320, struct.pack("<h", -16384)]*2)
            self.assertEqual(resolver.select.await_count, 3)
            self.assertNotEqual(tasks[0]["header"]["task_id"], tasks[1]["header"]["task_id"])
            self.assertEqual(tasks[0]["payload"], {"task_group":"audio", "task":"asr", "function":"recognition",
                "model":MODEL, "input":{}, "parameters":dict(PARAMS, format="pcm", sample_rate=16000,
                                                             intermediate_result_enabled=True)})
            mode = "stale"
            with self.assertRaises(ApiASRProtocolError):
                await turn()
            self.assertEqual(len(tasks), 3)
            mode = "cancel"
            with self.assertRaises(asyncio.CancelledError):
                await turn()
            mode = "normal"
            await turn()
            self.assertEqual(len(connections), 3)
            await pool.close_session("a")

    async def test_private_worker_revalidates_and_rotates_connection(self):
        keys, tasks, frames, endpoints = [], [], [], []

        async def provider(ws):
            keys.append(ws.request.headers["Authorization"])
            async for raw in ws:
                start = json.loads(raw)
                task = start["header"]["task_id"]
                tasks.append(task)
                async def emit(event, **payload):
                    await ws.send(json.dumps({"header":{"task_id":task, "event":event}, "payload":payload}))
                await emit("task-started")
                frames.append(await ws.recv())
                await emit("result-generated", output={"sentence":{
                    "sentence_id":1, "text":"说", "sentence_end":False}})
                frames.append(await ws.recv())
                self.assertEqual(json.loads(await ws.recv())["header"]["action"], "finish-task")
                await emit("result-generated", output={"sentence":{
                    "sentence_id":1, "text":"说完", "sentence_end":True}})
                await emit("task-finished")

        with tempfile.TemporaryDirectory() as folder:
            async with serve(provider, "127.0.0.1", 0) as upstream:
                def connector(uri, **kw):
                    endpoints.append(uri)
                    return connect(f"ws://127.0.0.1:{upstream.sockets[0].getsockname()[1]}", **kw)
                resolver = SimpleNamespace(select=AsyncMock())
                path = folder + "/worker.sock"
                app = create_app(resolver, provider_connector=connector)
                worker = uvicorn.Server(uvicorn.Config(app, uds=path, log_level="critical", access_log=False))
                running = asyncio.create_task(worker.serve())
                try:
                    async with asyncio.timeout(5):
                        while not worker.started:
                            await asyncio.sleep(.01)
                    legacy = "dashscope.aliyuncs.com"
                    workspace = "ws-test.cn-beijing.maas.aliyuncs.com"
                    for host, key in ((legacy,"first"), (legacy,"first"), (legacy,"rotated"), (workspace,"rotated")):
                        root = f"https://{host}/compatible-mode/v1"
                        resolver.select.return_value = ASRConfig("qwen", root, MODEL, key, PARAMS)
                        partial = asyncio.Queue()
                        remote = RemoteASRStream(ROUTE, partial.put_nowait, session_id="session", socket_path=path)
                        async with asyncio.timeout(3):
                            remote.append(bytes(320 * 4 + 4))
                            self.assertEqual(await partial.get(), "说")
                            remote.segment()
                            self.assertEqual(await remote.finish(), "说完")
                finally:
                    worker.should_exit = True
                    await running
        self.assertEqual(resolver.select.await_count, 4)
        self.assertEqual(endpoints, [f"wss://{host}/api-ws/v1/inference" for host in (legacy, legacy, workspace)])
        self.assertEqual(keys, ["Bearer first", "Bearer rotated", "Bearer rotated"])
        self.assertEqual(len(set(tasks)), 4)
        self.assertEqual(frames, [bytes(640), bytes(2)] * 4)
