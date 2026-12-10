import unittest
from omniduplex_native.stage_timing import StageTiming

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
