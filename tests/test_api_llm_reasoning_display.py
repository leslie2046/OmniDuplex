import ast
import importlib
import json
import os
from pathlib import Path
import runpy
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import httpx

from omniduplex_native.api_llm import ApiLLMConfig, stream_chat
from omniduplex_native.reasoning_display import (
    CLAIM, DELTA, DONE, MAX_BYTES, MAX_CHUNK, DisplayStream, capable, private_event, emit_native,
)


def config(provider="deepseek", model="deepseek-v4-flash", url="https://api.deepseek.com", thinking=True):
    return ApiLLMConfig(url, model, "fixture", provider=provider, enable_thinking=thinking)


class DisplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_dedicated_field_only_and_before_answer(self):
        events = [
            {"choices":[{"delta":{"reasoning_content":"display", "redacted_thinking":"secret", "signature":"opaque"}}]},
            {"choices":[{"delta":{"reasoning_content":" summary"}}]},
            {"choices":[{"delta":{"content":"answer"}}]},
            {"choices":[{"delta":{"reasoning_content":"not a pre-answer display", "content":"!"},"finish_reason":"stop"}]},
        ]
        transport = httpx.MockTransport(lambda _: httpx.Response(200,text="".join(
            "data: "+json.dumps(e)+"\n\n" for e in events)))
        for cfg, allowed in (
            (config(), True),
            (config(url="https://custom-proxy.example/v1"), False),
            (config(model="undeclared-model"), False),
            (config(thinking=False), False),
            (config("qwen", "qwen3.8-flash", "https://dashscope.aliyuncs.com/compatible-mode/v1"), True),
            (config("siliconflow", "Qwen/Qwen3.5-9B", "https://api.siliconflow.cn/v1"), True),
        ):
            with self.subTest(provider=cfg.provider, allowed=allowed):
                async with httpx.AsyncClient(transport=transport) as client:
                    outputs = [o async for o in stream_chat(cfg,[{"role":"user","content":"fixture"}],client=client)]
                public = [o.api_reasoning_display for o in outputs if o.api_reasoning_display]
                self.assertEqual([o.text for o in outputs if not o.api_reasoning_display], ["answer","answer!","answer!"])
                self.assertTrue(all(o.reasoning_content is None for o in outputs))
                if allowed:
                    self.assertEqual([e["type"] for e in public], [DELTA,DELTA,DONE])
                    self.assertEqual("".join(e.get("delta","") for e in public), "display summary")
                    self.assertEqual(len({e["segment_id"] for e in public}), 1)
                    self.assertTrue(all(o.text=="" for o in outputs if o.api_reasoning_display))
                else:
                    self.assertEqual(public, [])
                self.assertNotIn("opaque", repr(outputs))
                self.assertNotIn("secret", repr(outputs))
                self.assertNotIn("display summary", repr(outputs))

    def test_byte_cap_unicode_and_terminal(self):
        display = DisplayStream(config(), clock=lambda: 100.0)
        chunks = list(display.append("中😀"*20000))
        self.assertTrue(chunks)
        self.assertLessEqual(sum(len(e["delta"].encode()) for e in chunks), MAX_BYTES)
        self.assertTrue(all(private_event(e) and len(e["delta"].encode()) <= MAX_CHUNK for e in chunks))
        self.assertLessEqual(sum(len(e["delta"].encode()) for e in chunks + list(display.append("中"*2000))), MAX_BYTES)
        done = display.finish()
        self.assertEqual(done["type"], DONE)
        self.assertEqual(done["duration_ms"], 0)
        self.assertIsNone(display.finish())
        self.assertEqual(list(display.append("late")), [])
        self.assertIsNone(private_event({**done, "status": "cancelled"}))
        self.assertIsNone(private_event({**chunks[0], "secret":"hidden"}))

    def test_native_ownership_and_creation_order(self):
        event = next(DisplayStream(config()).append("visible summary"))
        session = NS(active_request_id="request-a", active_response_id=None, turn_id=5, epoch=2)
        order = []
        def begin(*, turn_id):
            self.assertEqual(turn_id, 5)
            session.active_response_id = "response-a"
            return "response-a"
        session.begin_response=begin
        session.active_response_accepts_model_turn=lambda t:t==5
        channel=NS(_ctx=NS(session=session,run=NS(closing=False)),
            _out=NS(emit=lambda payload:order.append(payload),emit_events=lambda ev:order.extend(ev)),
            response_created_payload=lambda rid,epoch:{"type":"response.created","response_id":rid})
        fake=ModuleType("omniduplex_native.reasoning_wire")
        fake.typed_event=lambda e,rid:{**e,"response_id":rid}
        source={CLAIM:event,"model_turn_id":5,"data_plane_request_id":"request-a"}
        with patch.dict(sys.modules, {"omniduplex_native.reasoning_wire":fake}):
            self.assertFalse(emit_native(channel,{**source,"data_plane_request_id":"stale"}))
            self.assertFalse(emit_native(channel,{**source,"model_turn_id":4}))
            self.assertEqual(order,[])
            self.assertTrue(emit_native(channel,source))
            self.assertEqual([x["type"] for x in order], ["response.created", DELTA])
            self.assertEqual(order[-1]["response_id"],"response-a")
            self.assertFalse(emit_native(channel,{**source,"model_turn_id":6}))
            channel._ctx.run.closing=True
            self.assertFalse(emit_native(channel,source))


class PinnedWire(unittest.IsolatedAsyncioTestCase):
    async def test_actual_pinned_base_and_model_channel_anchor(self):
        root=os.getenv("OMNI_WIRE_PINNED_SOURCE")
        if not root:
            self.skipTest("exact Native pin source not available")
        root=Path(root)
        base=ModuleType("vllm_omni.protocol.realtime.events")
        with patch.dict(sys.modules,{base.__name__:base}):
            exec(compile((root/"protocol/realtime/events.py").read_text(),str(root), "exec"),base.__dict__)
            # Import exact provider wire class against the pinned event base.
            import omniduplex_native.reasoning_wire as wire
            display=DisplayStream(config())
            for event in [next(display.append("approved text")),display.finish()]:
                typed=wire.typed_event(event,"resp")
                self.assertEqual(typed.to_realtime()["response_id"],"resp")
                self.assertEqual(typed.to_realtime()["type"],event["type"])
                self.assertNotIn("approved text",repr(typed))
                self.assertIsNone(typed.text)
        src=(root/"engine/duplex/session/model_channel.py").read_text()
        from omniduplex_native.patch_realtime_wire import REASONING_CHANNEL_EDITS
        for before, after in REASONING_CHANNEL_EDITS:
            if src.count(after)==1:
                continue
            self.assertEqual(src.count(before),1)
            src=src.replace(before,after,1)
        tree=ast.parse(src)
        method=next(node for node in ast.walk(tree) if isinstance(node,ast.AsyncFunctionDef)
                    and node.name=="_send_one_model_output_event")
        # Execute the actual patched owner-loop path without CUDA imports.
        env={}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[method],type_ignores=[])),"patched_model_channel","exec"),env)
        send=env["_send_one_model_output_event"]
        order=[]
        session=NS(active_request_id="owned",active_response_id=None,turn_id=4,epoch=1,
                   is_draining_request=lambda _:False,active_response_accepts_model_turn=lambda turn:turn==4)
        def begin(*,turn_id):
            self.assertEqual(turn_id,4)
            session.active_response_id="response-owner"
            return session.active_response_id
        session.begin_response=begin
        channel=NS(_ctx=NS(session=session,run=NS(closing=False,stream_request_id=None),
                           plugin=NS(data_plane=NS(is_terminal=lambda _:False))),
                   _out=NS(auto_responds=lambda:True,emit=lambda event:order.append(event),
                           emit_events=lambda events:order.extend(e.to_realtime() for e in events)),
                   response_created_payload=lambda rid,epoch:{"type":"response.created","response_id":rid})
        summary=next(DisplayStream(config()).append("approved text"))
        payload={CLAIM:summary,"data_plane_request_id":"owned","model_turn_id":4}
        self.assertEqual(await send(channel,{**payload,"data_plane_request_id":"stale"},expected_epoch=1),(None,False))
        self.assertEqual(await send(channel,payload,expected_epoch=0),(None,False))
        self.assertEqual(order,[])
        with patch.dict(sys.modules,{base.__name__:base,"omniduplex_native.reasoning_wire":wire}):
            self.assertEqual(await send(channel,payload,expected_epoch=1),(None,True))
        self.assertEqual([e["type"] for e in order],["response.created",DELTA])
        self.assertEqual(order[-1]["response_id"],"response-owner")
        self.assertNotIn("text",order[-1])
        # After cancellation the old provider request no longer owns the output,
        # and a new request can emit a separate display segment before any text.
        session.epoch=2
        session.active_request_id="new-owned"
        session.active_response_id="new-response"
        with patch.dict(sys.modules,{base.__name__:base,"omniduplex_native.reasoning_wire":wire}):
            self.assertEqual(await send(channel,payload,expected_epoch=2),(None,False))
            later={**payload,"data_plane_request_id":"new-owned",
                   CLAIM:next(DisplayStream(config()).append("new summary"))}
            self.assertEqual(await send(channel,later,expected_epoch=2),(None,True))
        self.assertEqual(order[-1]["response_id"],"new-response")
        self.assertNotEqual(order[-1]["segment_id"],order[-2]["segment_id"])
