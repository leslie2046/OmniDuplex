import unittest
from omniduplex_native.sentence_stream import SentenceQueue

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
