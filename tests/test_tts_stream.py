import asyncio
import os
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from omniduplex_native.tts_stream import Append, TextStream, aura_plan, condition, plan, submit_append


class StreamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.pool = NS(stage_vllm_config=NS(model_config=object()), append_text=AsyncMock())
        self.router = NS(stage_pools={3: self.pool}, _stage_receives_async_chunks=lambda _: False)
        self.req = NS(request_id="turn", session_owned=True, final_stage_id=4,
                      streaming=NS(bridge_states={}), prompt={})
        self.plugin = NS(stages=NS(aura=2), data_plane=NS(_requests={"turn": NS(audio_output=True)}))
        self.modules = patch.dict(sys.modules, {
            "vllm.tokenizers": NS(cached_tokenizer_from_config=lambda _: NS(
                encode=lambda s, add_special_tokens: list(s.encode()))),
            "vllm_omni.engine.messages": NS(TextInputUpdate=NS),
            "vllm_omni.engine.duplex.plugin": NS(PartialStageForward=NS),
            "vllm_omni.engine.duplex.sentence_tts": NS(
                SentenceTtsOutput=lambda rid, text: NS(request_id=rid, text=text)),
            "vllm_omni.model_executor.models.aura_omni.duplex.sentence_tts": NS(
                stage1_tts_text=lambda _, out, **kw: out.text, _note_talker_handoff=lambda *_: None),
            "vllm_omni.model_executor.stage_input_processors.aura_omni": NS(
                _speech_text=lambda s: s.removeprefix("<|respond|>"),
                is_control_text_prefix=lambda s: "<|respond|>".startswith(s),
                is_effectively_silent=lambda s: s == "<|silent|>"),
        })
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def feed(self, text, final=False, aura=False):
        out = NS(text=text, finished=final)
        if aura:
            return aura_plan(self.plugin, self.router, 2, out, self.req)
        return plan(self.router, 2, out, self.req, llm=2)

    async def test_single_prompt_across_punctuation(self):
        first = self.feed("你")
        self.assertTrue(first.is_final_update)
        info = {}
        condition(info, first.output)
        self.assertEqual(info["non_streaming_mode"], [False])
        self.assertFalse(info["input_stream"]["final"])
        self.assertIsNone(self.feed("你"))
        for text, final in [("你好。", False), ("你好。 第二", False), ("你好。 第二句", True),
                            ("你好。 第二句", True)]:
            await submit_append(self.pool, "turn", self.feed(text, final))
        updates = [call.args[0] for call in self.pool.append_text.await_args_list]
        self.assertEqual([u.final for u in updates], [False, False, True])
        self.assertTrue(all(u.request_id == "turn" for u in updates))
        ids = info["input_stream"]["token_ids"] + sum([u.token_ids for u in updates], [])
        self.assertEqual(bytes(ids).decode(), "你好。 第二句")

    def test_tools_and_empty_eof(self):
        self.assertIsNone(self.feed("<think>hidden"))
        self.assertIsNone(self.feed("<tool_call>{}</tool_call>", True))
        self.feed("查询")
        for tail in ["<to", "<tool_call>", "<tool_call>{}"]:
            self.assertIsNone(self.feed("查询" + tail))
        self.assertEqual(self.feed("查询<tool_call>{}</tool_call>", True), Append([], True))

    def test_aura(self):
        with patch.dict(os.environ, OMNI_INCREMENTAL_TTS="0"):
            self.assertIsNone(self.feed("你好", aura=True))
        with patch.dict(os.environ, OMNI_INCREMENTAL_TTS="1"):
            self.assertIsNone(self.feed("<|sil", aura=True))
            self.assertIsNone(self.feed("<|silent|>", True, True))
            self.assertEqual(self.feed("<|respond|>早", aura=True).output.text, "早")
            self.assertEqual(self.feed("<|respond|>早。好", True, True), Append(list("。好".encode()), True))

    async def test_cancel_propagates(self):
        self.pool.append_text.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await submit_append(self.pool, "turn", Append([7], False))

    def test_complete_or_text_only(self):
        self.assertIsNone(self.feed("全部", True))
        self.req.final_stage_id = 2
        self.assertIsNone(self.feed("仅文本"))
        info = {}
        condition(info, NS())
        self.assertEqual(info, {})

    def test_revision_and_utf8_tail(self):
        stream = TextStream()
        self.assertEqual(stream.advance("你�", False), "你")
        self.assertEqual(stream.advance("你好", False), "好")
        with self.assertRaises(ValueError):
            stream.advance("再见", True)

    def test_api_cumulative_text_and_blank_terminal(self):
        def api(text, final=False):
            out = NS(outputs=[NS(cumulative_text=text, text="")], finished=final)
            return plan(self.router, 2, out, self.req, llm=2)
        self.assertEqual(api("第一").output.text, "第一")
        self.assertEqual(api("第一句。第二"), Append(list("句。第二".encode()), False))
        self.assertEqual(api("", True), Append([], True))
