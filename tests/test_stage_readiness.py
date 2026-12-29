import unittest
from types import SimpleNamespace

from omniduplex_native.stage_readiness import snapshot
from omniduplex_native.local_models import configure, public_models


class Pool:
    def __init__(self, stage_id, distributed=True):
        self.stage_id = stage_id
        self.is_distributed = distributed
        self.live = [0, 2, 3]
        self.available = {0, 2}
        self.candidates = [(SimpleNamespace(last_heartbeat=99), 0),
                           (SimpleNamespace(last_heartbeat=1), 2),
                           (SimpleNamespace(last_heartbeat=99), 3),
                           (SimpleNamespace(last_heartbeat=99), 9)]

    def live_replica_ids(self):
        return self.live

    def is_replica_available(self, rid):
        return rid in self.available

    def _collect_serviceable_replicas(self):
        return self.candidates


class ReadinessTest(unittest.TestCase):
    def test_membership_not_container_state(self):
        pool = Pool(0)
        engine = SimpleNamespace(stage_pools=[pool, Pool(1, False)])
        result = snapshot(engine, now=100)
        self.assertEqual(result["stages"], [
            {"stage_id": 0, "mode": "coordinator", "attached": 3, "routable": 1},
            {"stage_id": 1, "mode": "local", "attached": 3, "routable": 2}])
        pool.live = []
        self.assertEqual(snapshot(engine, now=100)["stages"][0]["routable"], 0)
        self.assertNotIn("last_heartbeat", str(result))

    def test_bad_inventory(self):
        with self.assertRaises(ValueError):
            snapshot(SimpleNamespace(stage_pools=[Pool(2)]), now=100)
        with self.assertRaises(ValueError):
            snapshot(SimpleNamespace(stage_pools=[]), now=100)

    def test_future_and_stale_heartbeats(self):
        pool = Pool(0)
        pool.candidates = [(SimpleNamespace(last_heartbeat=106), 0),
                           (SimpleNamespace(last_heartbeat=float("nan")), 2)]
        self.assertEqual(snapshot(SimpleNamespace(stage_pools=[pool]), now=100)["stages"][0]["routable"], 0)


    def test_cascade_and_aura_read_declared_local_names_not_the_cli_alias_or_api_placeholder(self):
        configure({"pipeline":"omniduplex_cascade_judged", "stages":[
            {"stage_id":0,"model":"Qwen/ASR-Custom"},
            {"stage_id":1,"model":"/home/private/weights"},
            {"stage_id":2,"backend":"api","model":"namespace/placeholder"},
            {"stage_id":3,"model":"Qwen/Local-Voice"},
            {"stage_id":4,"model":"od_sk_credential"},
        ]})
        assert public_models()=={"asr":"Qwen/ASR-Custom","tts":"Qwen/Local-Voice"}
        configure({"pipeline":"aura_omni", "stages":[
            {"stage_id":1,"model":"aurateam/AURA_2"}, {"stage_id":2,"model":"model-local"},
        ]})
        assert public_models()=={"llm":"aurateam/AURA_2","tts":"model-local"}
        public_models().clear()
        assert public_models()["llm"]=="aurateam/AURA_2"
        configure({"pipeline":"unsupported","stages":[{"stage_id":1,"model":"unknown"}]})
        assert public_models()=={}


if __name__ == "__main__":
    unittest.main()



class LocalModelSelectionTest(unittest.TestCase):
    def test_select_both_sizes_and_preserve_other_pipeline_stages(self):
        from copy import deepcopy
        from pathlib import Path
        import yaml
        from omniduplex_native.local_models import select_cascade_models
        source = yaml.safe_load((Path(__file__).resolve().parents[1] / "deploy/native/cascade_judge_9b.yaml").read_text())
        for asr_size in ("0.6B", "1.7B"):
            for tts_size in ("0.6B", "1.7B"):
                profile = deepcopy(source)
                asr = f"Qwen/Qwen3-ASR-{asr_size}"
                tts = f"Qwen/Qwen3-TTS-12Hz-{tts_size}-CustomVoice"
                select_cascade_models(profile, {"OMNI_LOCAL_ASR_MODEL": asr, "OMNI_LOCAL_TTS_MODEL": tts})
                configure(profile)
                current = public_models()
                self.assertEqual(current["asr"], asr)
                self.assertEqual(current["tts"], tts)
                self.assertEqual(current["codec"], tts)
                self.assertEqual(profile["stages"][1:3], source["stages"][1:3])
        profile = deepcopy(source)
        self.assertFalse(select_cascade_models(profile, {}))
        with self.assertRaises(ValueError):
            select_cascade_models(profile, {"OMNI_LOCAL_TTS_MODEL": ""})
        aura = {"pipeline": "aura_omni"}
        self.assertFalse(select_cascade_models(aura, {"OMNI_LOCAL_TTS_MODEL": "invalid"}))
        self.assertEqual(aura, {"pipeline": "aura_omni"})
