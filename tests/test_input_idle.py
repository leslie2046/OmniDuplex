import unittest
from types import SimpleNamespace
from unittest.mock import patch
from omniduplex_native.input_idle import InputIdle, is_input

class InputIdleTest(unittest.TestCase):
    def test_direct_text_counts_as_input_but_commit_and_heartbeat_do_not(self):
        class Signal(SimpleNamespace):
            pass
        commands = SimpleNamespace(AppendAudio=bytes, AppendText=str, CreateItem=dict, SignalTurn=Signal)
        with patch.dict("sys.modules", {"vllm_omni.engine.duplex.commands":commands}):
            self.assertTrue(is_input(Signal(event="omniduplex.speech",signal_payload={"text":"欢迎"})))
            self.assertFalse(is_input(Signal(event="omniduplex.speech",signal_payload={"text":"","final":True})))
            self.assertFalse(is_input(Signal(event="heartbeat",signal_payload={})))

    def test_deadline_and_touch(self):
        idle = InputIdle(60, 100)
        self.assertEqual(idle.remaining(159), 1)
        self.assertEqual(idle.remaining(160), 0)
        idle.touch(155)
        self.assertEqual(idle.remaining(160), 55)

    def test_active_response_bounded_grace(self):
        idle = InputIdle(60, 0)
        idle.response("response.created", "r")
        self.assertEqual(idle.remaining(60), 1)
        self.assertEqual(idle.remaining(180), 0)
        idle.response("response.done", "r")
        self.assertEqual(idle.remaining(61), 0)

    @staticmethod
    def event(kind, **fields):
        return SimpleNamespace(type=kind, **fields)

    def begin(self, idle, *, now=0, rid="r", epoch=0):
        idle.observe(self.event("session.created", session={"playback_commit_policy": "ack_only"}), now)
        idle.observe(self.event("response.created", response={"id": rid, "metadata": {
            "duplex_event": {"epoch": epoch}}}), now)

    @staticmethod
    def cursor(sent, played=0, committed=None):
        return {"sent_ms": sent, "played_ms": played, "committed_ms": played if committed is None else committed}

    def audio(self, idle, now, sent, played=0, *, committed=None, rid="r", epoch=0):
        idle.observe(self.event("response.output_audio.delta", response_id=rid, metadata={
            "epoch": epoch, "playback": self.cursor(sent, played, committed)}), now)

    def done(self, idle, now, sent, played=0, *, committed=None, rid="r", epoch=0, status="completed"):
        idle.observe(self.event("response.done", response={"id": rid, "status": status, "metadata": {
            "epoch": epoch, "playback": self.cursor(sent, played, committed)}}), now)

    def ack(self, idle, now, sent, played, *, committed=None, rid="r", epoch=0, **overrides):
        details = {"item_id": "item_" + rid, "epoch": epoch, "played_ms": played,
                   "committed_ms": played if committed is None else committed,
                   "playback": self.cursor(sent, played, committed), **overrides}
        idle.observe(self.event("playback.acknowledged", details=details), now)

    def clear(self, idle, now, rid="r"):
        idle.observe(self.event("output_audio_buffer.cleared", response_id=rid), now)

    def test_scene_216604ms_playback_survives_180s_then_final_ack_restarts_idle(self):
        idle = InputIdle(60, 0)
        self.begin(idle, now=0.079)
        self.audio(idle, 3.824, 375)
        self.ack(idle, 4.0, 375, 100)
        # A 216.604-second reply was generated in ~20 seconds on the reported
        # staging system; at generation completion only 15.613s were played.
        self.audio(idle, 19.690, 216604, 100)
        self.ack(idle, 19.701, 216604, 15613)
        self.done(idle, 19.705, 216604, 15613)
        self.assertFalse(idle.active)
        for played in range(16000, 216604, 400):
            now = 3.824 + played / 1000
            self.assertGreater(idle.remaining(now), 0)
            self.ack(idle, now, 216604, played)
        self.assertGreater(idle.remaining(220.427), 0)
        self.ack(idle, 220.428, 216604, 216604)
        self.assertEqual(idle.remaining(220.428), 60)
        self.assertEqual(idle.remaining(280.428), 0)
        self.assertFalse(idle.playback)
        self.assertEqual(idle.last_input, 0)

    def test_reported_cutoff_checkpoint_and_duplicate_ack_stall(self):
        idle = InputIdle(60, 0)
        self.begin(idle)
        self.audio(idle, 3.824, 216604)
        self.ack(idle, 19.7, 216604, 15613)
        self.done(idle, 19.705, 216604, 15613)
        # Acknowledgements advance well beyond the previous hard cutoff.
        self.ack(idle, 90, 216604, 86176)
        self.ack(idle, 180.044, 216604, 176182)
        self.assertGreater(idle.remaining(180.062), 0)
        self.assertEqual(idle.playback["r"].last_progress, 180.044)
        # Even a duplicate and a stale post-terminal audio delta cannot buy time.
        self.ack(idle, 250, 216604, 176182)
        self.audio(idle, 299, 250000, 176182)
        self.ack(idle, 300, 216604, 176182)
        self.assertEqual(idle.playback["r"].sent, 216604)
        self.assertEqual(idle.playback["r"].last_progress, 180.044)
        self.assertGreater(idle.remaining(300.043), 0)
        self.assertEqual(idle.remaining(300.044), 0)
        self.ack(idle, 301, 216604, 176183)
        self.assertEqual(idle.remaining(301), 0)
        self.assertEqual(idle.last_input, 0)

    def test_no_progress_generation_only_and_no_ack_playback_are_bounded(self):
        idle = InputIdle(60, 0)
        self.begin(idle)
        self.audio(idle, 1, 1000)
        self.audio(idle, 50, 50000)
        self.audio(idle, 179, 200000)
        self.assertEqual(idle.remaining(180), 0)  # generation hard bound unchanged
        idle = InputIdle(60, 0)
        self.begin(idle)
        self.audio(idle, 3, 216604)
        self.done(idle, 20, 216604)
        self.ack(idle, 100, 216604, 0)
        self.assertGreater(idle.remaining(122.999), 0)
        self.assertEqual(idle.remaining(123), 0)  # 120s with no played advance

    def test_output_snapshots_do_not_restart_first_no_ack_window(self):
        idle = InputIdle(60, 0)
        self.begin(idle)
        self.audio(idle, 2, 1000)
        # A ledger snapshot alone is not a new verified ACK event.
        self.audio(idle, 30, 1000, 1000)
        self.audio(idle, 40, 2000, 1000)
        self.done(idle, 41, 2000, 1000)
        self.assertIsNone(idle.playback["r"].last_progress)
        self.assertGreater(idle.remaining(121.999), 0)
        self.assertEqual(idle.remaining(122), 0)

    def test_more_audio_while_generation_and_duplicate_or_commit_only_ack_do_not_renew(self):
        idle = InputIdle(60, 0)
        self.begin(idle)
        self.audio(idle, 1, 216604)
        self.ack(idle, 110, 216604, 100000, committed=90000)
        self.audio(idle, 210, 300000, 100000, committed=90000)
        self.ack(idle, 220, 300000, 100000, committed=95000)
        self.ack(idle, 229, 300000, 100000, committed=95000)
        self.assertEqual(idle.playback["r"].last_progress, 110)
        self.assertGreater(idle.remaining(229.999), 0)
        self.assertEqual(idle.remaining(230), 0)

    def test_full_chunk_acks_during_generation_are_real_progress_but_final_releases(self):
        idle = InputIdle(60, 0)
        self.begin(idle)
        self.audio(idle, 0.1, 1000)
        self.ack(idle, 1, 1000, 1000)
        for now in (50, 100, 150, 179, 181):
            prior = idle.playback["r"].played
            self.audio(idle, now, prior + 1000, prior)
            self.ack(idle, now + 0.1, prior + 1000, prior + 1000)
            self.assertGreater(idle.remaining(now + 0.1), 0)
        prior = idle.playback["r"].played
        self.audio(idle, 182, prior + 2000, prior)
        self.assertGreater(idle.remaining(182), 0)
        self.done(idle, 183, prior + 2000, prior)
        self.ack(idle, 184, prior + 2000, prior + 2000)
        self.assertFalse(idle.playback)
        self.assertEqual(idle.remaining(184), 60)
        self.assertEqual(idle.remaining(244), 0)

    def test_terminal_after_fully_played_chunk_restarts_idle(self):
        idle = InputIdle(60, 0)
        self.begin(idle)
        self.audio(idle, 1, 216604)
        self.ack(idle, 110, 216604, 200000)
        self.ack(idle, 181, 216604, 216604)
        self.assertGreater(idle.remaining(181), 0)  # still generating
        self.done(idle, 181.1, 216604, 216604)
        self.assertEqual(idle.remaining(181.1), 60)
        self.assertEqual(idle.remaining(241.1), 0)
        self.assertFalse(idle.playback)

    def test_invalid_acks_and_unrelated_generations_cannot_renew(self):
        idle = InputIdle(60, 0)
        self.begin(idle)
        self.audio(idle, 2, 216604)
        self.ack(idle, 90, 216604, 86000)
        self.done(idle, 91, 216604, 86000)
        invalid = [
            {"rid": "foreign"}, {"epoch": 1}, {"epoch": -1},
            {"item_id": "wrong"}, {"played_ms": True}, {"committed_ms": -1},
            {"played_ms": float("nan")}, {"played_ms": 216605},
            {"played_ms": 90000, "committed_ms": 90001},
            {"playback": self.cursor(216605, 90000)},
            {"playback": self.cursor(216604, 216605)},
            {"playback": self.cursor(216604, 89999)},
            {"playback": {"sent_ms": 216604, "committed_ms": 90000}},
        ]
        for change in invalid:
            with self.subTest(change=change):
                self.ack(idle, 209, 216604, 90000, **change)
                self.assertEqual(idle.playback["r"].last_progress, 90)
        self.ack(idle, 209, 216604, 85000)  # raw regressing
        self.ack(idle, 209, 216604, 86000)  # repeated
        idle.observe(self.event("session.heartbeat_ack"), 209)
        self.assertEqual(idle.remaining(210), 0)

    def test_raw_oversent_ack_poisoned_ledger_not_credited_even_if_later_sent_grows(self):
        idle = InputIdle(60, 0)
        self.begin(idle)
        self.audio(idle, 0, 1000)
        self.ack(idle, 10, 1000, 500)
        self.ack(idle, 20, 1000, 90000)
        self.audio(idle, 40, 100000, 90000)
        self.ack(idle, 100, 100000, 90000, played_ms=500, committed_ms=500)
        self.assertEqual(idle.playback["r"].last_progress, 10)
        self.done(idle, 100, 100000, 90000)
        self.assertEqual(idle.remaining(130), 0)

    def test_clear_truncate_and_late_ack_do_not_reopen(self):
        for stop in ("clear", "truncate", "final"):
            with self.subTest(stop=stop):
                idle = InputIdle(60, 0)
                self.begin(idle)
                self.audio(idle, 1, 216604)
                self.ack(idle, 100, 216604, 100000)
                self.done(idle, 101, 216604, 100000)
                self.assertGreater(idle.remaining(181), 0)
                if stop == "clear":
                    self.clear(idle, 181)
                elif stop == "truncate":
                    self.ack(idle, 181, 216604, 100001, truncate=True)
                else:
                    # Actual playback completed even if history commit lags.
                    self.ack(idle, 181, 216604, 216604, committed=216603)
                self.assertEqual(idle.remaining(181), 60 if stop == "final" else 0)
                self.ack(idle, 182, 216604, 100002)
                self.done(idle, 182, 216604, 100002)
                self.assertEqual(idle.remaining(182), 59 if stop == "final" else 0)

    def test_actual_final_ack_12386_not_12387_and_sixty_seconds_from_playback(self):
        for timeout in (60, 15):
            with self.subTest(timeout=timeout):
                idle = InputIdle(timeout, 0)
                self.begin(idle)
                self.audio(idle, 2, 12386)
                self.done(idle, 3, 12386, 775)
                self.ack(idle, 13.18, 12386, 12362)
                self.ack(idle, 13.195, 12386, 12387) # field incident: 1ms too high
                self.assertIsNone(idle.last_playback_end)
                self.assertEqual(idle.playback["r"].acked_played, 12362)
                self.assertGreater(idle.remaining(133.179), 0)
                self.assertEqual(idle.remaining(133.18), 0)
                # Exact floor closes playback and starts the configured idle window.
                self.ack(idle, 13.195, 12386, 12386)
                self.assertEqual(idle.last_playback_end, 13.195)
                self.assertAlmostEqual(idle.remaining(13.195), timeout)
                self.ack(idle, 14, 12386, 12386)
                self.done(idle, 14, 12386, 12386)
                self.assertEqual(idle.last_playback_end, 13.195)
                self.assertEqual(idle.remaining(13.195+timeout), 0)
                idle.touch(13.195+timeout-1)
                self.assertEqual(idle.remaining(13.195+timeout), timeout-1)

    def test_late_final_and_failed_or_cleared_do_not_renew(self):
        for stop in ("late_final","failed","cancelled","clear","truncate"):
            with self.subTest(stop=stop):
                idle=InputIdle(60,0)
                self.begin(idle)
                self.audio(idle,1,1000)
                self.ack(idle,10,1000,900)
                self.done(idle,11,1000,900,status=stop if stop in ("failed","cancelled") else "completed")
                if stop=="clear":
                    self.clear(idle,12)
                elif stop=="truncate":
                    self.ack(idle,12,1000,950,truncate=True)
                else:
                    self.ack(idle,131 if stop=="late_final" else 12,1000,1000)
                self.assertIsNone(idle.last_playback_end)
                self.assertEqual(idle.remaining(131),0)

    def test_expired_playback_owner_cannot_renew_even_with_other_live_activity(self):
        idle=InputIdle(60,0)
        self.begin(idle)
        self.audio(idle,1,1000)
        self.ack(idle,10,1000,900)
        self.done(idle,11,1000,900)
        idle.touch(129) # unrelated genuine newer input keeps session alive
        self.ack(idle,131,1000,1000)
        self.assertIsNone(idle.last_playback_end)
        self.assertEqual(idle.remaining(131),58)
        self.assertEqual(idle.remaining(189),0)

    def test_ledger_snapshot_without_valid_ack_does_not_complete(self):
        idle=InputIdle(60,0)
        self.begin(idle)
        self.audio(idle,1,1000,1000)
        self.done(idle,2,1000,1000)
        self.assertIsNone(idle.last_playback_end)
        self.assertIn("r",idle.playback)
        self.ack(idle,3,1000,1000)
        self.assertEqual(idle.last_playback_end,3)
        self.assertEqual(idle.remaining(63),0)

    def test_disabled_completed_playback_stays_disabled(self):
        idle=InputIdle(0,0)
        self.begin(idle)
        self.audio(idle,1,1000)
        self.done(idle,2,1000)
        self.ack(idle,3,1000,1000)
        self.assertIsNone(idle.remaining(999))

    def test_current_epoch_and_multiple_responses_are_isolated(self):
        idle = InputIdle(60, 0)
        self.begin(idle, rid="old", epoch=0)
        self.audio(idle, 1, 216604, rid="old")
        self.ack(idle, 100, 216604, 100000, rid="old")
        self.done(idle, 101, 216604, 100000, rid="old")
        self.begin(idle, now=110, rid="peer", epoch=0)
        self.audio(idle, 111, 200000, rid="peer")
        self.ack(idle, 112, 200000, 1000, rid="peer")
        self.clear(idle, 113, rid="old")
        self.assertIn("peer", idle.playback)
        self.assertNotIn("old", idle.playback)
        self.begin(idle, now=115, rid="new", epoch=1)
        self.assertNotIn("peer", idle.playback)
        self.ack(idle, 116, 200000, 2000, rid="peer", epoch=0)
        self.ack(idle, 116, 200000, 2000, rid="peer", epoch=1)
        self.audio(idle, 117, 200000, 2000, rid="peer", epoch=0)
        self.assertNotIn("peer", idle.playback)
        self.audio(idle, 118, 10000, rid="new", epoch=1)
        self.ack(idle, 119, 10000, 1000, rid="new", epoch=1)
        self.ack(idle, 120, 10000, 2000, rid="new", epoch=0)
        self.assertEqual(idle.playback["new"].last_progress, 119)
        self.done(idle, 121, 10000, 1000, rid="new", epoch=1)
        self.assertGreater(idle.remaining(238.999), 0)
        self.assertEqual(idle.remaining(239), 0)

    def test_non_ack_policy_and_text_replies_keep_existing_behavior(self):
        for policy in ("none", "ack_only"):
            with self.subTest(policy=policy):
                idle = InputIdle(60, 0)
                e = self.event
                idle.observe(e("session.created", session={"playback_commit_policy": policy}), 0)
                idle.observe(e("response.created", response={"id": "r"}), 0)
                if policy != "ack_only":
                    self.audio(idle, 1, 100)
                idle.observe(e("response.done", response={"id": "r", "metadata": {}}), 2)
                self.assertEqual(idle.remaining(61), 0)

    def test_disabled(self):
        self.assertIsNone(InputIdle(0, 0).remaining(999))
