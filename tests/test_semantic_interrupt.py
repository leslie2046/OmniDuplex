import unittest
from dataclasses import replace

from omniduplex_native.semantic_interrupt import (
    Conclusion, Effect, Owner, SemanticInterruptGate, Verdict, judge_verdict,
)


class HeadMailboxVerdictTest(unittest.TestCase):
    def setUp(self):
        self.gate = SemanticInterruptGate()
        self.owner = Owner(epoch=4, config_revision=2)
        self.probe = self.begin()
        self.assertIsNotNone(self.probe)

    def begin(self, request="private-judge", turn="input-b", old="assistant-a", timeout=5):
        return self.gate.begin(
            self.owner, request_id=request, input_id=turn, old_response_id=old,
            now=10, timeout_s=timeout,
        )

    def verdict(self, result, *, response="assistant-a", owner=None, now=11, probe=None):
        return self.gate.complete(
            probe or self.probe, result, owner=owner or self.owner,
            playing_response_id=response, now=now,
        )

    def test_only_exact_positive(self):
        for s in (None, {}, "NO. YES", "Probably YES", "", "YES NO", "X" * 900):
            with self.subTest(s=s):
                self.assertIs(judge_verdict(s, yes_label="YES", no_label="NO"), Verdict.UNKNOWN)
        self.assertIs(judge_verdict(" yes\n", yes_label="YES", no_label="NO"), Verdict.YES)
        self.assertIs(judge_verdict("No", yes_label="YES", no_label="NO"), Verdict.NO)
        self.assertIs(judge_verdict("yes", yes_label="yes", no_label="YES"), Verdict.UNKNOWN)
        self.assertIs(judge_verdict("1", yes_label="1", no_label="0"), Verdict.YES)

    def test_positive_once_targets_only_old_reply(self):
        self.assertEqual(self.verdict(Verdict.YES), Conclusion(Effect.REPLACE, "assistant-a", "input-b"))
        self.assertEqual(self.verdict(Verdict.YES), Conclusion(Effect.IGNORE))

    def test_negative_no_replay_or_next_reply(self):
        self.assertEqual(self.verdict(Verdict.NO), Conclusion(Effect.RESTORE, "assistant-a", "input-b"))

    def test_no_response_after_old_finished(self):
        self.assertEqual(self.verdict(Verdict.NO, response=None), Conclusion(Effect.DISCARD, input_id="input-b"))

    def test_positive_after_old_finished_can_answer_without_cancelling(self):
        self.assertEqual(self.verdict(Verdict.YES, response=None), Conclusion(Effect.NEW_REPLY, input_id="input-b"))

    def test_changed_response_not_cancelled_or_restored(self):
        self.assertEqual(self.verdict(Verdict.YES, response="assistant-new"), Conclusion(Effect.DISCARD, input_id="input-b"))

    def test_policy_or_epoch_change_invalidates(self):
        self.assertEqual(self.verdict(Verdict.YES, owner=Owner(5, 2)), Conclusion(Effect.DISCARD, input_id="input-b"))
        p = self.begin(request="judge-new")
        self.assertEqual(self.verdict(Verdict.YES, owner=Owner(4, 3), probe=p), Conclusion(Effect.DISCARD, input_id="input-b"))

    def test_timeout_is_restore_not_cancel_and_late_positive_is_stale(self):
        self.assertEqual(
            self.gate.expire(self.probe, owner=self.owner, playing_response_id="assistant-a", now=14),
            Conclusion(Effect.IGNORE),
        )
        self.assertEqual(
            self.gate.expire(self.probe, owner=self.owner, playing_response_id="assistant-a", now=15),
            Conclusion(Effect.RESTORE, "assistant-a", "input-b"),
        )
        self.assertEqual(self.verdict(Verdict.YES, now=16), Conclusion(Effect.IGNORE))

    def test_late_positive_reverts_even_if_timer_was_delayed(self):
        self.assertEqual(self.verdict(Verdict.YES, now=15), Conclusion(Effect.RESTORE, "assistant-a", "input-b"))

    def test_forged_equal_probe_is_not_accepted(self):
        self.assertEqual(self.verdict(Verdict.YES, probe=replace(self.probe)), Conclusion(Effect.IGNORE))
        self.assertIs(self.gate.pending, self.probe)

    def test_pending_is_bounded_and_old_completion_does_not_touch_next(self):
        self.assertIsNone(self.begin(request="second"))
        self.assertIs(self.gate.invalidate(), self.probe)
        next_probe = self.begin(request="new", old="assistant-new")
        self.assertEqual(self.verdict(Verdict.YES), Conclusion(Effect.IGNORE))
        self.assertIs(self.gate.pending, next_probe)
        self.assertEqual(
            self.verdict(Verdict.YES, response="assistant-new", probe=next_probe),
            Conclusion(Effect.REPLACE, "assistant-new", "input-b"),
        )

    def test_invalid_or_unbounded_id_or_timeout(self):
        self.gate.invalidate()
        self.assertIsNone(self.begin(request=""))
        self.assertIsNone(self.begin(request="r" * 300))
        self.assertIsNone(self.begin(timeout=999))
        self.assertIsNone(self.begin(timeout=float("nan")))


if __name__ == "__main__":
    unittest.main()
