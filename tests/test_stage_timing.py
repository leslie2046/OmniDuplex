import unittest
from types import SimpleNamespace
from omniduplex_native.stage_timing import (StageTiming, llm_token_counts, llm_reasoning_observed, llm_api_usage,
                                             talker_output_visible, talker_terminal_success)

class StageTimingTest(unittest.TestCase):
    def test_remote_asr_and_native_judge_share_origin(self):
        t = StageTiming()
        t.seed_api_asr((10, 10.25))
        self.assertEqual(t.snapshot()["0"]["omni_api_asr_total_ms"], 250)
        self.assertIs(t.snapshot()["0"]["omni_api_asr_completed"], True)
        t.observe(1, {1:10.3}, 10.4, nonempty=True, finished=True)
        self.assertAlmostEqual(t.snapshot()["1"]["omni_observed_submit_ms"], 300)
        self.assertAlmostEqual(t.snapshot()["1"]["omni_observed_first_ms"], 400)
        before = t.snapshot()["0"]
        t.seed_api_asr((20,21))
        t.observe(0, {0:10.5}, 11, nonempty=True, finished=True)
        self.assertEqual(t.snapshot()["0"], before)
        for invalid in (None, (0,1), (True,2), (2,1), (1,float("nan")), (1,100)):
            other = StageTiming()
            other.seed_api_asr(invalid)
            self.assertIsNone(other.origin)
            self.assertEqual(other.snapshot(), {})

    def test_first_output_and_prewarms(self):
        t = StageTiming()
        t.observe(0, {0:10, 3:10.1}, 10.2, nonempty=True, finished=True)
        t.observe(3, {0:10, 3:10.4}, 10.5, nonempty=True)
        t.observe(3, {0:10, 3:11}, 11.2, nonempty=True)
        row = t.snapshot()["3"]
        self.assertAlmostEqual(row["omni_observed_submit_ms"],100)
        self.assertAlmostEqual(row["omni_observed_first_ms"],500)
        self.assertAlmostEqual(row["omni_observed_last_ms"],1200)
        self.assertNotIn("omni_observed_finish_ms",row)

    def test_tool_only_prewarms_codec_without_fabricating_output(self):
        from omniduplex_native.request_trace import request_trace_snapshot
        t=StageTiming()
        t.observe(2,{2:10,4:10.125},10.25,nonempty=True,finished=True)
        trace=request_trace_snapshot({"data_plane_request_id":"tool-only","stage_metrics":t.snapshot()})
        self.assertEqual(trace["stages"]["4"],{"omni_observed_submit_ms":125})
        self.assertEqual(trace["stages"]["2"]["omni_observed_finish_ms"],250)

    def test_empty_output_and_independent_request(self):
        a, b = StageTiming(), StageTiming()
        a.observe(4,{0:10,4:10.1},10.2)
        b.observe(4,{4:20},20.5,nonempty=True,finished=True)
        self.assertNotIn("omni_observed_first_ms",a.snapshot()["4"])
        self.assertAlmostEqual(b.snapshot()["4"]["omni_observed_first_ms"],500)
        self.assertAlmostEqual(b.snapshot()["4"]["omni_observed_finish_ms"],500)

    def test_snapshot_is_independent(self):
        a=StageTiming()
        a.observe(0,{0:10},10.1,nonempty=True)
        a.snapshot()["0"]["omni_observed_first_ms"]=999
        self.assertAlmostEqual(a.snapshot()["0"]["omni_observed_first_ms"],100)

    def test_cumulative_llm_tokens_and_first_batch(self):
        t=StageTiming()
        t.observe(2,{2:10},10.1,nonempty=True)
        t.observe_llm_tokens(2,10.1,input_tokens=80,output_tokens=2)
        self.assertNotIn("omni_llm_tps",t.snapshot()["2"])
        t.observe_llm_tokens(2,10.5,input_tokens=80,output_tokens=22)
        t.observe_llm_tokens(2,11,input_tokens=80,output_tokens=22)
        row=t.snapshot()["2"]
        self.assertEqual(row["omni_llm_input_tokens"],80)
        self.assertEqual(row["omni_llm_output_tokens"],22)
        self.assertAlmostEqual(row["omni_llm_tps"],50)
        self.assertAlmostEqual(row["omni_llm_tpot_ms"],20)
        self.assertAlmostEqual(row["omni_llm_decode_ms"],400)
        t.observe_llm_tokens(2,12,input_tokens=80,output_tokens=1)
        self.assertNotIn("omni_llm_tps",t.snapshot()["2"])

    def test_actual_token_ids(self):
        item=SimpleNamespace(token_ids=[3],cumulative_token_ids=[1,2,3])
        inner=SimpleNamespace(prompt_token_ids=[4,5],outputs=[item])
        self.assertEqual(llm_token_counts(SimpleNamespace(request_output=inner)),(2,3))
        self.assertEqual(llm_token_counts(SimpleNamespace()),(None,None))

    def test_remote_usage_requires_explicit_terminal_request(self):
        item = SimpleNamespace(api_usage=(13, 7))
        output = SimpleNamespace(request_output=SimpleNamespace(outputs=[item]))
        self.assertIsNone(llm_api_usage(output))
        item.api_request_completed = True
        self.assertEqual(llm_api_usage(output), (13, 7))
        for pair in ((None, 7), (True, 7), (3.5, 8), (-1, 9), (10_000_001, 9), None):
            item.api_usage = pair
            self.assertEqual(llm_api_usage(output), (None, None))
        item.api_usage = (0, 0)
        self.assertEqual(llm_api_usage(output), (0, 0))
        item.api_request_completed = False
        self.assertIsNone(llm_api_usage(output))

    def test_reasoning_evidence_is_strict_and_request_local(self):
        item = SimpleNamespace(api_reasoning_observed=True)
        output = SimpleNamespace(request_output=SimpleNamespace(outputs=[item]))
        self.assertIs(llm_reasoning_observed(output), True)
        item.api_reasoning_observed = False
        self.assertIs(llm_reasoning_observed(output), False)
        item.api_reasoning_observed = 1
        self.assertIsNone(llm_reasoning_observed(output))
        self.assertIsNone(llm_reasoning_observed(SimpleNamespace()))

    def test_talker_uses_native_nonempty_and_true_terminal(self):
        pool=SimpleNamespace(has_non_empty_output=lambda out: bool(out.token_ids))
        self.assertTrue(talker_output_visible(pool,SimpleNamespace(token_ids=[42])))
        self.assertFalse(talker_output_visible(pool,SimpleNamespace(token_ids=[])))
        terminal=SimpleNamespace(finish_reason=SimpleNamespace(name="STOP"),is_segment_finished=False)
        self.assertTrue(talker_terminal_success(terminal))
        terminal.is_segment_finished=True
        self.assertFalse(talker_terminal_success(terminal))
        terminal.is_segment_finished=False
        terminal.finish_reason.name="ABORT"
        self.assertFalse(talker_terminal_success(terminal))
        t=StageTiming()
        t.observe(3,{2:10,3:10.1},10.2,nonempty=True,output_kind="upstream_nonempty")
        t.observe(3,{2:10,3:10.3},10.4,nonempty=True,output_kind="upstream_nonempty")
        t.observe(3,{2:10,3:10.3},10.5,finished=True,raw_terminal=True)
        t.observe(3,{2:10,3:10.3},10.51,nonempty=True,output_kind="upstream_nonempty")
        row=t.snapshot()["3"]
        self.assertAlmostEqual(row["omni_observed_first_ms"],200)
        self.assertAlmostEqual(row["omni_observed_last_ms"],510)
        self.assertAlmostEqual(row["omni_observed_raw_terminal_ms"],500)
        self.assertAlmostEqual(row["omni_observed_finish_ms"],510)
        self.assertEqual(row["omni_observed_output_kind"],"upstream_nonempty")

    def test_codec_snapshot_uses_real_observations(self):
        from unittest.mock import patch
        from omniduplex_native.stage_timing import StageTiming
        t = StageTiming()
        t.observe(3, {0: 10, 3: 10.3, 4: 10}, 11, nonempty=True)
        with patch("omniduplex_native.codec_timing.read", side_effect=lambda rid, kind: (10.4, 10.6) if kind == "frame" else (10.5, 10.5)):
            with patch("time.perf_counter", return_value=12):
                snapshot = t.codec_snapshot("duplex-s.test", 3, 4)
        self.assertAlmostEqual(snapshot["3"]["omni_codec_first_ms"], 400)
        self.assertAlmostEqual(snapshot["3"]["omni_codec_last_ms"], 600)
        self.assertAlmostEqual(snapshot["4"]["omni_codec_recv_ms"], 500)
