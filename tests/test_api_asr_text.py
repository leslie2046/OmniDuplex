"""ASR raw model envelopes must not be confused with natural-language content."""
import json
import unittest

import httpx

from omniduplex_native.api_asr import ASRConfig, transcribe
from omniduplex_native.text import qwen_asr_text
from omniduplex_native.volcengine_asr import Segments, PARTIAL, COMPLETED


class TranscriptTests(unittest.IsolatedAsyncioTestCase):
    def test_qwen_explicit_envelope_and_unmarked_speech(self):
        for text, expected in (
            (" language is important ", "language is important"),
            ("Language English", "Language English"),
            ("language None", "language None"),
            ("language Chinese<asr_text>你好", "你好"),
            ("language English\n<asr_text>Language learning matters", "Language learning matters"),
            ("language None<asr_text>", ""),
            ("language None<asr_text>Actual speech", "Actual speech"),
            ("", ""),
        ):
            with self.subTest(text=text):
                self.assertEqual(qwen_asr_text(text), expected)

    async def test_http_provider_already_decoded_plain_text(self):
        cfg = ASRConfig("siliconflow", "https://api.siliconflow.cn/v1", "model", "test")
        for text in ("language is important", "literal <asr_text> token"):
            self.assertEqual(await transcribe(cfg, b"fake-wav",
                transport=httpx.MockTransport(lambda _: httpx.Response(200,json={"text":text}))),text)

    def test_ws_provider_partial_and_final_are_plain_text(self):
        s=Segments()
        for kind,text in ((PARTIAL,"language is"), (COMPLETED,"language is important <asr_text>")):
            s.ingest({"type":kind,"item_id":"a","content_index":0,
                      "partial_transcript" if kind==PARTIAL else "transcript":text})
            if kind==PARTIAL:
                self.assertEqual(s.snapshot(),text)
        s.ingest({"type":"input_audio_buffer.committed","item_id":"a","previous_item_id":None})
        self.assertEqual(s.finish(),"language is important <asr_text>")
