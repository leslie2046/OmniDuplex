"""Private Head-to-Worker ASR scope contract; no provider or paid calls."""
import asyncio
import json
import unittest
from contextlib import asynccontextmanager

import httpx

from omniduplex_native.api_asr_worker import RemoteASRStream, close_realtime_asr
from omniduplex_native.patch_managed_streaming_asr import ASR_CLOSE, ASR_CLOSE_ANCHOR, close_source

ROUTE = {"route": "oda_" + "a"*60, "connection_ref": "asr:fixture",
         "model_id": "seed-asr-realtime-2.0", "parameters": {"delay": "medium"}}


class Socket:
    def __init__(self):
        self.messages = []
        self.ending = asyncio.Event()

    async def send(self, message):
        self.messages.append(message)
        if message == '{"finish":true}':
            self.ending.set()

    async def recv(self):
        await self.ending.wait()
        return '{"final":"fixture"}'


class ScopedTransport(unittest.IsolatedAsyncioTestCase):
    async def test_private_initial_scope_and_legacy_one_turn(self):
        for scope in ("asr_"+"b"*32, None):
            with self.subTest(scope=scope):
                socket=Socket()

                @asynccontextmanager
                async def connect(**kwargs):
                    self.assertEqual(kwargs["uri"],"ws://asr-api/stream")
                    yield socket

                stream=RemoteASRStream(ROUTE,lambda _:None,session_id=scope,connector=connect)
                stream.append(b"\0"*1280)
                self.assertEqual(await stream.finish(),"fixture")
                expected={"route":ROUTE}
                if scope is not None:
                    expected["session"]=scope
                self.assertEqual(json.loads(socket.messages[0]),expected)
                self.assertEqual(socket.messages[1:], [b"\0"*1280, '{"finish":true}'])

    async def test_close_tombstone_is_scope_only_and_best_effort(self):
        seen=[]
        def handler(request):
            seen.append((str(request.url),json.loads(request.content)))
            if len(seen)==1:
                return httpx.Response(204)
            raise httpx.ConnectError("fixture",request=request)
        transport=httpx.MockTransport(handler)
        await close_realtime_asr("asr_old_scope",transport=transport)
        await close_realtime_asr("asr_prior_scope",transport=transport)
        await close_realtime_asr("",transport=transport)
        self.assertEqual(seen,[
            ("http://asr-api/session/close",{"session":"asr_old_scope"}),
            ("http://asr-api/session/close",{"session":"asr_prior_scope"}),
        ])

    def test_close_hook_requires_all_four_real_teardown_anchors(self):
        source="class Runner:\n"
        for i in range(4):
            source+=f"    async def close{i}(self):\n"+ASR_CLOSE_ANCHOR
        changed=close_source(source)
        self.assertEqual(changed.count(ASR_CLOSE),4)
        self.assertEqual(close_source(changed),changed)
        compile(changed,"<teardown>","exec")
        with self.assertRaisesRegex(RuntimeError,"teardown boundary"):
            close_source(source.replace(ASR_CLOSE_ANCHOR,"        pass\n",1))
        with self.assertRaisesRegex(RuntimeError,"Incomplete"):
            close_source(source.replace(ASR_CLOSE_ANCHOR,ASR_CLOSE_ANCHOR+ASR_CLOSE,1))
