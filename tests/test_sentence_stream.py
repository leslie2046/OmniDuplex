import unittest
from omniduplex_native.sentence_stream import SentenceQueue
from omniduplex_native.text import speech_prefix

class SentenceQueueTests(unittest.TestCase):
    def test_sentence_before_finish_and_order(self):
        q = SentenceQueue()
        q.feed("你好。第二", finished=False)
        self.assertEqual(q.take(), "你好。")
        q.feed("你好。第二句。尾巴", finished=True)
        self.assertIsNone(q.take())
        self.assertTrue(q.accept_park(1, (2150,), 1.0))
        self.assertEqual(q.take(), "第二句。")
        self.assertFalse(q.accept_park(1, (2150,), 1.1))
        self.assertTrue(q.accept_park(2, (2150,), 1.2))
        self.assertEqual(q.take(), "尾巴")

    def test_revision_after_emission_rejected(self):
        q = SentenceQueue()
        q.feed("你好。继续", finished=False)
        self.assertEqual(q.take(), "你好。")
        with self.assertRaises(RuntimeError):
            q.feed("再见。", finished=True)

    def test_short_answer_flush(self):
        q = SentenceQueue()
        q.feed("你好", finished=True)
        self.assertEqual(q.take(), "你好")

    def test_tool_envelope_never_reaches_tts(self):
        for call in (
            '<tool_call>{"name":"weather","arguments":{"city":"上海"}}</tool_call>',
            '<tool_call><function=weather><parameter=city>上海</parameter></function></tool_call>',
        ):
            q = SentenceQueue()
            prefix = "我查一下。"
            for i in range(1, len(prefix + call) + 1):
                q.feed(speech_prefix((prefix + call)[:i]), finished=i == len(prefix + call))
            self.assertEqual(q.take(), prefix)
            self.assertTrue(q.accept_park(1, (2150,), 1.0))
            self.assertIsNone(q.take())

    def test_tool_only_never_creates_sentence(self):
        q = SentenceQueue()
        raw = '<tool_call>{"name":"weather","arguments":{}}</tool_call>'
        for i in range(1, len(raw) + 1):
            q.feed(speech_prefix(raw[:i]), finished=i == len(raw))
        self.assertIsNone(q.take())
        self.assertTrue(q.finished)

    def test_followup_is_independent_and_suppresses_reasoning(self):
        q = SentenceQueue()
        q.feed(speech_prefix("<think>private reasoning"), finished=False)
        q.feed(speech_prefix("<think>private reasoning</think>今天晴天。"), finished=True)
        self.assertEqual(q.take(), "今天晴天。")
