"""Hardware-free contract tests for both distributed native pipelines."""
from copy import deepcopy
import os
import secrets
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins"))
from omniduplex_native import cluster_config as cfg, cluster_routes as routes
from omniduplex_native.cluster_admission import Admissions, worker_request
from omniduplex_native.cluster_registry import Registry, signature
from omniduplex_native.cluster_start import configure


def manifest():
    return cfg.read(ROOT / "deploy/native/cluster-example/cluster.json")


def stage(sid, model="model"):
    return {"model_config": {"model": model}, "stage_pipeline_config": {"stage_id": sid},
            "scheduler_config": {"max_num_seqs": 1}}


class Pool:
    def __init__(self):
        self._replica_id_to_addr = {}
        self._affinity = {}
        self.live = {}

    def add(self, rid):
        self.live[rid] = time.time()
        self._replica_id_to_addr[rid] = f"address-{rid}"

    def _collect_serviceable_replicas(self):
        return [(SimpleNamespace(last_heartbeat=stamp), rid) for rid, stamp in self.live.items()]

    def is_replica_available(self, rid):
        return rid in self.live


class Cluster:
    def __init__(self, mode="cascade", data=None):
        self.data = data or manifest()
        self.mode = mode
        self.spec = self.data["pipelines"][mode]
        self.now = 0
        self.count = 0
        expected = {sid: signature(stage(sid)) for sid in range(len(cfg.NAMES[mode]))}
        self.m = Registry(self.data, mode, "generation", "profile", expected, reader=lambda: cfg.validate(self.data))
        self.m.pools = [Pool() for _ in expected]
        self.admissions = Admissions(self.m, clock=lambda: self.now)
        for slot in self.spec["workers"]:
            self.add(slot, 0)

    def message(self, slot, sid):
        spec = cfg.placements(self.data, self.mode)[slot]
        self.count += 1
        peer = self.data["nodes"][spec["node"]]["address"]
        return {"stage_id": sid, "replica_id": -1, "replica_bind_address": peer,
                "stage_config": stage(sid), "deployment_id": self.m.generation,
                "cluster_worker": {"slot": slot, "profile": self.m.profile, "boot": f"{self.count:032x}",
                                   "placement": cfg.digest(spec)}}, peer

    def add(self, slot, rid):
        for sid in cfg.placements(self.data, self.mode)[slot]["stages"]:
            msg, peer = self.message(slot, sid)
            assert self.m.permit(msg, peer)
            self.m.registered(msg, rid)
            self.m.pools[sid].add(rid)

    def prepare(self, number=1, *, api=None, services=(), probe=None, bind=True):
        admin = self.admissions
        offer = admin.offer(api or {}, probe)
        selected = routes.select(offer, routes.path(self.mode, services),
                                 [h.allocation for h in admin.tickets.values()],
                                 probe=bool(probe), pin=offer.get("probe_pin"))
        token = admin.prepare(f"{number:032x}", selected, api or {}, probe,
                              token=secrets.token_hex(32), sampled=offer["sampled"])
        if bind:
            admin.claim(token)
            admin.bind(token, str(number))
            admin.reserve(str(number))
        return token, selected

    def probe(self, slot="all", *, count=2, delta="AQA=", delay=0):
        admin = self.admissions
        code = admin.control("probe", slot, {})["probe"]
        token, allocation = self.prepare(0, probe=code)
        for sid, rid in routes.replicas(allocation).items():
            assert admin.observe("0", sid, rid, "request")
        for i in range(count):
            name = f"response-{i}"
            admin.observe_delivery("0", {"type": "response.output_audio.delta", "delta": delta, "response_id": name})
            admin.observe_delivery("0", {"type": "response.done", "response": {"status": "completed", "id": name}})
        self.now += delay
        admin.release("0")
        assert not admin.valid(token)
        return code


class Topology(unittest.TestCase):
    def test_connector_scope_and_worker_evidence(self):
        with patch.dict(os.environ, _OD_CLUSTER_PIPELINE="cascade", _OD_CLUSTER_SLOT="head"):
            self.assertEqual(cfg.connector_scope("generation"), "generation")
            os.environ.update(_OD_CLUSTER_SLOT="voice", _OD_CLUSTER_REPLICA="7",
                              _OD_CLUSTER_STAGE="3", _OD_CLUSTER_NODE="b",
                              _OD_CLUSTER_GENERATION="generation")
            first = cfg.connector_scope("generation")
            os.environ["_OD_CLUSTER_STAGE"] = "4"
            self.assertEqual(cfg.connector_scope("generation"), first)
            self.assertNotEqual(cfg.connector_scope("other"), first)
            os.environ["_OD_CLUSTER_SLOT"] = "voice-two"
            self.assertNotEqual(cfg.connector_scope("generation"), first)
            with self.assertLogs("vllm_omni.omniduplex.cluster_admission") as records:
                worker_request(SimpleNamespace(request_id="private-request"))
            line, = records.output
            self.assertIn("node=b slot=voice-two stage=4 replica=7", line)
            self.assertIn(routes.reference("private-request"), line)
            self.assertNotIn("private-request", line)

    def test_both_real_profiles_and_worker_identity(self):
        data = manifest()
        for mode, filename in (("cascade", "cascade_judge_9b"), ("minicpm-o", "minicpmo")):
            spec = data["pipelines"][mode]
            profile = yaml.safe_load((ROOT / f"deploy/native/{filename}.yaml").read_text())
            effective = cfg.apply_profile(profile, data, mode)
            self.assertEqual(profile["stages"][0]["mm_processor_cache_gb"], 0)
            self.assertEqual(profile["duplex_session"]["max_sessions"], spec["max_sessions"])
            self.assertEqual(effective, cfg.apply_profile(profile, data, mode))
            broken = deepcopy(profile)
            broken["stages"][-1].pop("input_connectors")
            with self.assertRaises(ValueError):
                cfg.apply_profile(broken, data, mode)
            with patch.dict(os.environ, OMNI_CLUSTER_KEY="a"*32, OMNI_CLUSTER_ADMIN_KEY="b"*32):
                head = configure(mode, spec["head"], "head", "none", "0", data=data)
                self.assertIn("none", head)
                self.assertEqual(head[head.index("--host")+1], "127.0.0.1")
                for name, placement in cfg.placements(data, mode).items():
                    for sid, gpu in zip(placement["stages"], placement["gpus"]):
                        worker = configure(mode, placement["node"], name, str(sid), gpu, data=data)
                        self.assertIn("--headless", worker)
                        self.assertEqual(worker[worker.index("--omni-replica-address")+1],
                                         data["nodes"][placement["node"]]["address"])
                        with self.assertRaises(ValueError):
                            configure(mode, placement["node"], name, str(sid), "9", data=data)

    def test_reject_conflicting_hosts_connectors_and_implicit_profiles(self):
        for change in (lambda d: d["nodes"]["a"].update(address="1.1.1.1"),
                       lambda d: d["nodes"]["b"].update(address=d["nodes"]["a"]["address"]),
                       lambda d: d["pipelines"]["cascade"]["workers"]["voice"].update(gpus=["0"]),
                       lambda d: d["pipelines"]["minicpm-o"]["workers"]["voice"].update(unit="tts"),
                       lambda d: d["pipelines"]["minicpm-o"].update(master_port=29580),
                       lambda d: d["pipelines"]["minicpm-o"].update(api=True),
                       lambda d: d["pipelines"]["cascade"].update(unknown=True),
                       lambda d: d["pipelines"]["cascade"]["workers"].pop("chat"),
                       lambda d: d["nodes"]["b"]["gpus"].update({"0": True})):
            data = manifest()
            change(data)
            with self.assertRaises(ValueError):
                cfg.validate(data)

    def test_registration_trust_domain_generation_and_replay(self):
        c = Cluster()
        m = c.m
        msg, peer = c.message("ear", 0)
        self.assertFalse(m.permit(msg, peer))
        boot = m.members[0, 0].boot
        m.retire(0, 0)
        for row, addr in ((msg, "10.78.0.1"), ({**msg, "stage_id": 1}, peer),
                          ({**msg, "replica_id": 0}, peer), ({**msg, "deployment_id": "old"}, peer),
                          ({**msg, "stage_config": stage(0, "wrong")}, peer),
                          ({**msg, "cluster_worker": {**msg["cluster_worker"], "boot": boot}}, peer),
                          ({**msg, "cluster_worker": {**msg["cluster_worker"], "slot": "chat"}}, peer)):
            self.assertFalse(m.permit(row, addr))
        self.assertTrue(m.permit(msg, peer))
        m.registered(msg, 1)
        m.retire(0, 0)
        self.assertIn((0, 1), m.members)
        c.data["nodes"]["a"]["gpus"]["0"] += 1
        with self.assertRaisesRegex(ValueError, "rebuild"):
            m.inventory()


class Routing(unittest.TestCase):
    def test_invalid_or_silent_responses_do_not_enable_admission(self):
        for mode in cfg.UNITS:
            c = Cluster(mode)
            c.probe(delay=21)
            self.assertFalse(c.m.probed)
            for delta in ("AAA=", "AA==", "bad", ""):
                c = Cluster(mode)
                c.probe(delta=delta)
                self.assertFalse(c.m.probed)
            a = c.admissions
            code = a.control("probe", "all", {})["probe"]
            a.control("drain", "all", {})
            a.control("seal", "all", {})
            with self.assertRaises(routes.Rejected):
                a.offer({}, code)

    def test_real_capacity_accounting_warmup_pin_expire_and_drain(self):
        for mode in cfg.UNITS:
            c = Cluster(mode)
            a = c.admissions
            with self.assertRaises(routes.Rejected):
                c.prepare()
            c.probe(count=1)
            self.assertFalse(c.m.probed)
            code = c.probe()
            with self.assertRaises(routes.Rejected):
                a.offer({}, code)
            slot = "chat" if mode == "cascade" else "brain"
            sid = 2 if mode == "cascade" else 0
            token, selected = c.prepare()
            self.assertEqual(a.route("1", sid), 0)
            with self.assertRaises(routes.Rejected):
                a.claim(token)
            with self.assertRaisesRegex(routes.Rejected, "capacity_exhausted"):
                c.prepare(2)
            c.now = 15
            a.renew(token)
            a.control("drain", slot, {})
            with self.assertRaisesRegex(routes.Rejected, "not_drained"):
                a.control("seal", slot, {})
            self.assertEqual(a.route("1", sid), 0)
            self.assertFalse(a.observe("1", sid, 99, "old"))
            c.now = 36
            with self.assertRaises(routes.Rejected):
                a.renew(token)
            self.assertFalse(a.observe("1", sid, 0, "late"))
            a.release("1")
            a.release("1")
            self.assertEqual(a.status({})["leases"], [])
            a.control("seal", slot, {})
            with self.assertRaises(routes.Rejected):
                a.prepare("a"*32, selected, {}, token="b"*64, sampled=c.now)

    def test_online_add_drain_remove_and_same_generation_isolation(self):
        for mode in cfg.UNITS:
            c = Cluster(mode)
            c.probe()
            a = c.admissions
            first, first_path = c.prepare()
            for slot, plan in list(c.spec["workers"].items()):
                extra = slot + "-two"
                c.spec["workers"][extra] = deepcopy(plan)
                c.add(extra, 2)
                self.assertEqual(c.m.workers()[extra]["state"], "probe_required")
            c.probe("voice-two")
            # Probe uses the least-occupied peer for each other unit.
            second, second_path = c.prepare(2)
            self.assertFalse(set(first_path["workers"]) & set(second_path["workers"]))
            a.control("drain", "voice", {})
            a.release("1")
            a.control("seal", "voice", {})
            for sid in cfg.UNITS[mode]["speech"]:
                self.assertEqual(a.mark_unavailable(sid, 0), [])
                self.assertEqual(a.route("2", sid), 2)
            self.assertTrue(a.valid(second))
            self.assertFalse(a.valid(first))
            self.assertEqual(c.m.generation, "generation")

    def test_only_matching_path_fails_including_api_only_llm(self):
        c = Cluster()
        c.probe()
        a = c.admissions
        api = {"llm": {"ready": True, "limit": 2, "active": 0}}
        token, path = c.prepare(api=api, services=["llm"])
        self.assertNotIn("chat", path["workers"])
        self.assertEqual(a.route("1", 2), 1)
        self.assertEqual(a.mark_unavailable(2, 0), [])
        self.assertTrue(a.valid(token))
        a.release("1")
        with self.assertRaises(routes.Rejected):
            c.prepare(2)
        c.prepare(3, api=api, services=["llm"])
        a.release("3")
        c.add("chat", 2)
        with self.assertRaises(routes.Rejected):
            c.prepare(4)
        c.probe("chat")
        with self.assertRaises(routes.Rejected):
            c.prepare(5, api={"llm": {"ready": False}}, services=["llm"])
        c.prepare(6)
        self.assertEqual(a.route("6", 2), 2)
        self.assertEqual(a.mark_unavailable(2, 2), ["6"])
        self.assertFalse(a.observe("6", 2, 2, "late"))

    def test_hardware_charged_once_across_both_heads(self):
        data = manifest()
        data["pipelines"]["minicpm-o"]["workers"]["brain"].update(node="a", gpus=["1"])
        data["nodes"]["a"]["gpus"]["1"] = 1
        cascade = Cluster(data=data)
        other = Cluster("minicpm-o", data)
        cascade.probe()
        other.probe()
        _, active = cascade.prepare()
        self.assertEqual(len(routes.hardware(active)), 4)
        with self.assertRaisesRegex(routes.Rejected, "capacity_exhausted"):
            routes.select(other.admissions.offer({}), routes.path("minicpm-o"), [active])
        cascade.admissions.control("drain", "all", {})
        with self.assertRaisesRegex(routes.Rejected, "service_maintenance"):
            routes.select(cascade.admissions.offer({}), routes.path("cascade"), [])
        other.prepare()

    def test_lost_heartbeat_and_partial_rollback(self):
        c = Cluster()
        c.probe()
        a = c.admissions
        token, selected = c.prepare(bind=False)
        c.now += 25
        self.assertFalse(a.status({})["leases"])
        with self.assertRaises(routes.Rejected):
            a.claim(token)
        c.m.pools[4].live[0] -= 80
        with self.assertRaises(routes.Rejected):
            a.prepare("a"*32, selected, {}, token="b"*64, sampled=c.now)
        self.assertFalse(a.tickets)
        self.assertEqual(c.m.workers()["voice"]["state"], "unavailable")
        c.prepare(api={"tts": {"ready": True}}, services=["tts"])

    def test_cancel_before_prepare_and_delayed_renewal(self):
        c = Cluster()
        c.probe()
        a = c.admissions
        offer = a.offer({})
        selection = routes.select(offer, routes.path("cascade"), [])
        self.assertTrue(a.cancel("a"*64))
        with self.assertRaises(routes.Rejected):
            a.prepare("b"*32, selection, {}, token="a"*64, sampled=offer["sampled"])
        c.now = 11
        with self.assertRaises(routes.Rejected):
            a.prepare("b"*32, selection, {}, token="c"*64, sampled=offer["sampled"])
        token, _ = c.prepare()
        c.now += 19
        a.renew(token)
        # Even a very slow POST must expire before the DB's 30 second lease.
        c.now += 7
        self.assertFalse(a.valid(token))
        with self.assertRaises(routes.Rejected):
            a.renew(token)
        a.release("1")
        self.assertFalse(a.tickets)


if __name__ == "__main__":
    unittest.main()
