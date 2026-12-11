import unittest
from types import SimpleNamespace
from omniduplex_native.stage_timing import StageTiming, llm_token_counts

class StageTimingTest(unittest.TestCase):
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
