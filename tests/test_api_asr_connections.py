"""Real loopback WebSockets for reusable ASR scopes. No external API calls."""
import asyncio
import base64
import json
import struct
import unittest
from dataclasses import replace
from unittest.mock import patch
from collections import defaultdict

import httpx
import uvicorn
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from omniduplex_native.api_asr import ASRConfig, ApiASRError
from omniduplex_native.api_asr_worker import create_app, RemoteASRStream
from omniduplex_native.volcengine_asr import MODEL, ROOT, ENDPOINT, PARTIAL, COMPLETED

CONFIG = ASRConfig("volcengine", ROOT, MODEL, "fixture-key", {"delay": "low"})
ROUTE = {"route": "oda_" + "a"*60, "connection_ref": "asr:fixture", "model_id": MODEL,
         "parameters": CONFIG.parameters}
FRAME = struct.pack("<320f", *([.25]*320))


class Provider:
    def __init__(self):
        self.connections = 0
        self.sockets = {}
        self.commands = defaultdict(list)
        self.closed = set()
        self.reject_once = False
        self.late_on_append = False
        self.hold_final = False
        self.final_gate = asyncio.Event()
        self.commit_seen = asyncio.Event()
        self.hold_first_ready = False
        self.ready_requested = asyncio.Event()
        self.ready_gate = asyncio.Event()

    @staticmethod
    async def emit(ws, kind, **fields):
        await ws.send(json.dumps({"type": kind, **fields}))

    async def handler(self, ws):
        n = self.connections = self.connections + 1
        self.sockets[n] = ws
        total = 0
        last = None
        i = 0
        item = lambda: f"provider-{n}-item-{i+1}"
        async def segment():
            nonlocal total, last, i
            ident = item()
            i += 1
            await self.emit(ws, "input_audio_buffer.committed", item_id=ident, previous_item_id=last)
            await self.emit(ws, "conversation.item.done", item={"id": ident})
            if self.hold_final:
                await self.final_gate.wait()
            await self.emit(ws, COMPLETED, item_id=ident, content_index=0, transcript=f"句{n}-{i}")
            last = ident
            total = 0
        try:
            async for raw in ws:
                e = json.loads(raw)
                kind = e["type"]
                self.commands[n].append(kind)
                if kind == "session.create":
                    if self.hold_first_ready and n==1:
                        self.ready_requested.set()
                        await self.ready_gate.wait()
                    await self.emit(ws, "session.created", session={"id": f"s{n}"})
                elif kind == "input_audio_buffer.append":
                    total += len(base64.b64decode(e["audio"]))
                    if self.late_on_append and last:
                        self.late_on_append = False
                        await self.emit(ws, PARTIAL, item_id=last, content_index=0, partial_transcript="旧轮禁止出现")
                    if total == 640:
                        await self.emit(ws, PARTIAL, item_id=item(), content_index=0, partial_transcript=f"临时{n}-{i+1}")
                    if total >= 50*16000*2:
                        await segment()
                elif kind == "input_audio_buffer.commit":
                    self.commit_seen.set()
                    if self.reject_once:
                        self.reject_once = False
                        await self.emit(ws, "error", error={"type":"invalid_request_error",
                            "code":"input_audio_buffer_commit_empty", "event_id":e["event_id"]})
                    else:
                        assert total >= 300*16*2
                        await segment()
                elif kind == "session.close":
                    if total:
                        await segment()
                    await self.emit(ws, "session.closed")
        except ConnectionClosed:
            pass
        finally:
            self.closed.add(n)


class ASRConnections(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.provider = Provider()
        self.upstream = await serve(self.provider.handler, "127.0.0.1", 0)
        p = self.upstream.sockets[0].getsockname()[1]
        def connector(uri, **kw):
            assert uri == ENDPOINT
            assert kw["additional_headers"] == {"X-Api-Key":"fixture-key"}
            return connect(f"ws://127.0.0.1:{p}", **kw)
        class Resolver:
            reject_once = False
            calls = 0
            config = CONFIG
            async def select(self, route):
                self.calls += 1
                if self.reject_once:
                    self.reject_once = False
                    raise ApiASRError("ASR model unavailable or stale")
                return self.config
        self.resolver = Resolver()
        app = create_app(self.resolver, max_concurrent=2, provider_connector=connector, idle_seconds=.3)
        self.worker = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0,
            lifespan="on", log_level="critical", access_log=False))
        self.task = asyncio.create_task(self.worker.serve())
        for _ in range(100):
            if self.worker.started:
                break
            await asyncio.sleep(.01)
        self.assertTrue(self.worker.started)
        port = self.worker.servers[0].sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/stream"
        self.http = f"http://127.0.0.1:{port}"

    async def asyncTearDown(self):
        self.worker.should_exit = True
        await self.task
        self.upstream.close()
        await self.upstream.wait_closed()

    async def turn(self, scope, frames=20, route=ROUTE, packet=FRAME):
        snapshots = []
        async with connect(self.url) as ws:
            await ws.send(json.dumps({"route":route, **({"session":scope} if scope else {})}))
            for _ in range(frames):
                await ws.send(packet)
            await ws.send('{"finish":true}')
            while True:
                e = json.loads(await asyncio.wait_for(ws.recv(), 3))
                if "partial" in e:
                    snapshots.append(e["partial"])
                else:
                    final = e["final"]
                    break
        return final, snapshots

    async def eventually(self, check):
        for _ in range(80):
            if check():
                return
            await asyncio.sleep(.01)
        self.fail("expected lifecycle transition not observed")

    async def preconnect(self, scope, route=ROUTE):
        async with httpx.AsyncClient(base_url=self.http,trust_env=False) as client:
            r=await client.post("/session/preconnect",json={"session":scope,"route":route})
        self.assertEqual(r.status_code,204)

    async def test_ready_only_two_parallel_and_next_turn_reuse(self):
        with patch.dict("os.environ",{},clear=True):
            await asyncio.gather(self.preconnect("a"),self.preconnect("b"))
            await self.preconnect("capacity-shed")
        self.assertEqual(self.provider.connections,2)
        self.assertEqual(list(self.provider.commands.values()),[["session.create"]]*2)
        self.assertEqual(self.resolver.calls,2)
        results=await asyncio.gather(self.turn("a"),self.turn("b"))
        self.assertEqual(len({x[0] for x in results}),2)
        self.assertEqual(self.provider.connections,2)
        self.assertEqual(self.resolver.calls,4)
        await asyncio.gather(self.turn("a"),self.turn("b"))
        self.assertEqual(self.provider.connections,2)
        self.assertEqual(self.resolver.calls,6)
        for events in self.provider.commands.values():
            self.assertEqual(events.count("session.create"),1)
            self.assertEqual(events.count("input_audio_buffer.commit"),2)

    async def test_preconnect_disabled_batch_and_unused_close_without_empty_commit(self):
        with patch.dict("os.environ",{"OMNI_ASR_PRECONNECT":"0"}):
            await self.preconnect("disabled")
        with patch.dict("os.environ",{"OMNI_ASR_PRECONNECT":"1"}):
            batch={k:v for k,v in ROUTE.items() if k!="parameters"}
            batch["model_id"]="batch-fixture"
            await self.preconnect("batch",batch)
            self.assertEqual(self.provider.connections,0)
            self.assertEqual(self.resolver.calls,0)
            await self.preconnect("expire")
            await self.eventually(lambda:1 in self.provider.closed)
            self.assertEqual(self.provider.commands[1],["session.create"])
            await self.preconnect("close")
            async with httpx.AsyncClient(base_url=self.http,trust_env=False) as client:
                await client.post("/session/close",json={"session":"close"})
            await self.eventually(lambda:2 in self.provider.closed)
            self.assertEqual(self.provider.commands[2],["session.create"])

    async def test_foreground_cancels_unready_provider_no_replayed_audio(self):
        self.provider.hold_first_ready=True
        with patch.dict("os.environ",{"OMNI_ASR_PRECONNECT":"1"}):
            pending=asyncio.create_task(self.preconnect("a"))
            try:
                await asyncio.wait_for(self.provider.ready_requested.wait(),1)
                self.assertEqual((await self.turn("a"))[0],"句2-1")
                await pending
                self.assertEqual(self.provider.connections,2)
                self.assertEqual(self.provider.commands[1],["session.create"])
                self.assertEqual(self.provider.commands[2].count("input_audio_buffer.append"),20)
            finally:
                self.provider.ready_gate.set()
                if not pending.done():
                    pending.cancel()
                await asyncio.gather(pending,return_exceptions=True)

    async def test_preconnected_idle_unsolicited_frame_never_reaches_input(self):
        with patch.dict("os.environ",{"OMNI_ASR_PRECONNECT":"1"}):
            await self.preconnect("stale")
            await self.provider.emit(self.provider.sockets[1], PARTIAL,item_id="foreign",
                                     content_index=0,partial_transcript="迟到")
            await self.eventually(lambda:1 in self.provider.closed)
            self.assertEqual((await self.turn("stale"))[0],"句2-1")
            self.assertEqual(self.provider.commands[1],["session.create"])
        self.assertEqual(self.provider.connections,2)

    async def test_timing_explicit_first_preconnected_vs_cross_turn_reuse(self):
        with patch.dict("os.environ",{"OMNI_ASR_PRECONNECT":"1"}),self.assertLogs("uvicorn.error",level="INFO") as log:
            await self.preconnect("a")
            await self.turn("a")
            await self.turn("a")
        lines=[line for line in log.output if "stream_asr_timing" in line]
        self.assertEqual(len(lines),2)
        self.assertIn("reused=True",lines[0])
        self.assertIn("preconnected=True",lines[0])
        self.assertIn("reused=True",lines[1])
        self.assertIn("preconnected=False",lines[1])

    async def test_preconnect_revocation_and_changed_config_before_first_audio(self):
        with patch.dict("os.environ",{"OMNI_ASR_PRECONNECT":"1"}):
            await self.preconnect("a")
            self.resolver.reject_once=True
            with self.assertRaises(ConnectionClosed):
                await self.turn("a")
            await self.eventually(lambda:1 in self.provider.closed)
            self.assertEqual(self.provider.commands[1],["session.create"])
            await self.preconnect("b")
            self.resolver.config=replace(CONFIG,parameters={"delay":"medium"})
            self.assertEqual((await self.turn("b"))[0],"句3-1")
            self.assertEqual(self.provider.commands[2],["session.create"])
            self.assertEqual(self.provider.connections,3)

    async def test_authorization_reject_retires_idle_without_tombstoning(self):
        self.assertEqual((await self.turn("a"))[0], "句1-1")
        self.assertEqual((await self.turn("b"))[0], "句2-1")
        self.resolver.reject_once = True
        with self.assertRaises(ConnectionClosed):
            await self.turn("a")
        await self.eventually(lambda: 1 in self.provider.closed)
        self.assertNotIn(2, self.provider.closed)
        self.assertEqual(self.provider.connections,2)
        self.assertEqual((await self.turn("b"))[0], "句2-2")
        self.assertEqual((await self.turn("a"))[0], "句3-1")

    async def test_same_scope_normal_commit_short_tail_retires_and_legacy(self):
        text1, _ = await self.turn("a", frames=15)  # exact 300ms
        self.assertEqual(text1, "句1-1")
        text2, p = await self.turn("a")
        self.assertEqual(text2, "句1-2")
        self.assertTrue(all("1-1" not in t for t in p))
        self.assertEqual(self.provider.connections, 1)
        self.assertEqual(self.provider.commands[1].count("session.create"), 1)
        self.assertEqual(self.provider.commands[1].count("input_audio_buffer.commit"), 2)
        text3, _ = await self.turn("a", frames=12)
        self.assertEqual(text3, "句1-3")
        self.assertEqual(self.provider.commands[1][-1], "session.close")
        self.assertEqual(self.provider.commands[1].count("input_audio_buffer.append"), 47)
        await self.eventually(lambda: 1 in self.provider.closed)
        self.assertEqual((await self.turn("a"))[0], "句2-1")
        self.assertEqual((await self.turn(None))[0], "句3-1")
        self.assertEqual(self.provider.commands[3][-1], "session.close")

    async def test_automatic_internal_segment_has_no_reuse_and_flushes_short_tail(self):
        # A 50s natural provider auto-commit + 100ms tail. No replay, close
        # instead of a potentially ambiguous extra manual commit.
        final, _ = await self.turn("long", frames=501, packet=FRAME*5)
        self.assertEqual(final, "句1-1句1-2")
        self.assertNotIn("input_audio_buffer.commit", self.provider.commands[1])
        self.assertEqual(self.provider.commands[1].count("input_audio_buffer.append"), 501)
        self.assertEqual(self.provider.commands[1][-1], "session.close")
        self.assertEqual((await self.turn("long"))[0], "句2-1")

    async def test_correlated_commit_rejection_flushes_without_replay(self):
        self.provider.reject_once = True
        self.assertEqual((await self.turn("a"))[0], "句1-1")
        self.assertEqual(self.provider.commands[1].count("input_audio_buffer.append"), 20)
        self.assertEqual(self.provider.commands[1][-2:], ["input_audio_buffer.commit", "session.close"])
        self.assertEqual((await self.turn("a"))[0], "句2-1")

    async def test_active_final_does_not_start_idle_timer_then_idle_closes(self):
        self.provider.hold_final = True
        task = asyncio.create_task(self.turn("a"))
        await asyncio.wait_for(self.provider.commit_seen.wait(), 1)
        await asyncio.sleep(.35)
        self.assertFalse(task.done())
        self.assertNotIn(1, self.provider.closed)
        self.provider.final_gate.set()
        self.assertEqual((await task)[0], "句1-1")
        await self.eventually(lambda: 1 in self.provider.closed)
        self.assertEqual(self.provider.commands[1][-1], "session.close")
        self.assertEqual((await self.turn("a"))[0], "句2-1")

    async def test_late_old_item_during_reuse_not_exposed_and_socket_retired(self):
        await self.turn("a")
        self.provider.late_on_append = True
        final, snapshots = await self.turn("a")
        self.assertEqual(final, "句1-2")
        self.assertNotIn("旧轮禁止出现", "".join(snapshots))
        self.assertEqual((await self.turn("a"))[0], "句2-1")

    async def test_idle_remote_event_scope_rotation_and_independent_sessions(self):
        await self.turn("a")
        await self.provider.emit(self.provider.sockets[1], PARTIAL, item_id="provider-1-item-1",
                                 content_index=0, partial_transcript="迟到")
        await self.eventually(lambda: 1 in self.provider.closed)
        self.assertEqual((await self.turn("a"))[0], "句2-1")
        self.assertEqual((await self.turn("b"))[0], "句3-1")
        self.assertEqual((await self.turn("a"))[0], "句2-2")
        async with httpx.AsyncClient(trust_env=False) as client:
            self.assertEqual((await client.post(self.http+"/session/close", json={"session":"a"})).status_code,204)
            self.assertEqual((await client.get(self.http+"/status")).json()["active"],0)
        await self.eventually(lambda: 2 in self.provider.closed)
        self.assertNotIn(3, self.provider.closed)
        self.assertEqual((await self.turn("b"))[0], "句3-2")
        with self.assertRaises(ConnectionClosed):
            await self.turn("a")
        self.assertEqual(self.provider.connections,3)

    async def test_cancel_pending_commit_rejects_old_scope_and_new_scope_recovers(self):
        self.provider.hold_final = True
        task = asyncio.create_task(self.turn("old"))
        await asyncio.wait_for(self.provider.commit_seen.wait(),1)
        async with httpx.AsyncClient(trust_env=False) as client:
            self.assertEqual((await client.post(self.http+"/session/close", json={"session":"old"})).status_code,204)
        with self.assertRaises(ConnectionClosed):
            await task
        self.provider.final_gate.set()
        self.provider.hold_final = False
        self.assertEqual((await self.turn("new"))[0], "句2-1")
        with self.assertRaises(ConnectionClosed):
            await self.turn("old")
        self.assertEqual(self.provider.connections,2)


    async def test_idle_remote_close_and_route_version_change(self):
        self.assertEqual((await self.turn("a"))[0], "句1-1")
        await self.provider.sockets[1].close()
        await self.eventually(lambda: 1 in self.provider.closed)
        self.assertEqual((await self.turn("a"))[0], "句2-1")
        rotated = {**ROUTE, "route":"oda_"+"b"*60}
        self.assertEqual((await self.turn("a", route=rotated))[0], "句3-1")
        await self.eventually(lambda: 2 in self.provider.closed)

    async def test_two_concurrent_active_scopes_are_independent(self):
        self.provider.hold_final = True
        left = asyncio.create_task(self.turn("left"))
        right = asyncio.create_task(self.turn("right"))
        await self.eventually(lambda: self.provider.connections == 2 and
            all("input_audio_buffer.commit" in self.provider.commands[n] for n in (1,2)))
        self.provider.final_gate.set()
        results = await asyncio.gather(left, right)
        self.assertEqual({r[0] for r in results}, {"句1-1","句2-1"})
        for final, snapshots in results:
            self.assertTrue(all(final[1:2] in snapshot for snapshot in snapshots))
        a, b = await asyncio.gather(self.turn("left"), self.turn("right"))
        self.assertEqual({a[0], b[0]}, {"句1-2","句2-2"})
        self.assertEqual(self.provider.connections,2)


    async def test_head_private_stream_reuses_socket_after_final(self):
        def connector(path, uri, **kw):
            return connect(self.url, **kw)
        for i in (1, 2):
            snapshots = []
            stream = RemoteASRStream(ROUTE, snapshots.append, session_id="head-scope", connector=connector)
            for _ in range(20):
                stream.append(FRAME)
            self.assertEqual(await stream.finish(), f"句1-{i}")
            self.assertTrue(all(f"1-{i}" in text for text in snapshots))
        self.assertEqual(self.provider.connections, 1)
        self.assertEqual(self.provider.commands[1].count("input_audio_buffer.commit"), 2)


if __name__ == "__main__":
    unittest.main()
