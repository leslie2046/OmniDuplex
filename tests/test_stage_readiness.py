import unittest
from types import SimpleNamespace

from omniduplex_native.stage_readiness import snapshot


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


if __name__ == "__main__":
    unittest.main()
