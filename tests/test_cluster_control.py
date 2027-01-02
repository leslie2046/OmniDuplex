"""Deployment, node isolation and maintenance evidence without a GPU."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import cluster
import cluster_agent as agent
import cluster_probe
from pipeline_config import load_instances
from omniduplex_native import cluster_config as cfg, cluster_ops


EXAMPLE = ROOT / "deploy/native/cluster-example/cluster.json"


def project(mode="cascade", node="a", api=False):
    data = cfg.read(EXAMPLE)
    data["pipelines"][mode]["api"] = api
    return cluster.Project(data, mode, node, EXAMPLE.parent, env_file=ROOT / ".env.pipeline.example")


class Deployment(unittest.TestCase):
    def test_worker_only_and_head_command_scope(self):
        for mode in cfg.UNITS:
            services = {}
            for node in ("a", "b", "c"):
                local = project(mode, node).services
                self.assertFalse(set(local) & set(services))
                services.update(local)
                self.assertEqual("head" in local, node == "a")
                for name, service in local.items():
                    self.assertEqual(service["network_mode"], "host")
                    self.assertEqual(service["ipc"], "host")
                    self.assertEqual(service["command"][:2], [mode, node])
                    self.assertEqual(service["deploy"]["resources"]["reservations"]["devices"][0]["device_ids"],
                                     [service["command"][-1]])
                    if name != "head":
                        self.assertFalse(any(k.endswith(("_KEY", "_TOKEN", "_SECRET")) for k in service["environment"]))
                        self.assertNotIn("api-stage-socket", json.dumps(service))
                    else:
                        self.assertEqual("OMNI_LLM_API_ROUTE_SECRET" in service["environment"], mode == "cascade")
            self.assertEqual(len(services), len(cfg.NAMES[mode]) + 1)
        self.assertEqual(set(project(node="b", api=True).services), {"worker-ear-0"})
        self.assertTrue(set(cluster.API_SERVICES) <= set(project(api=True).services))

    def test_cascade_local_signed_overrides_use_a_separate_key(self):
        env = dict(OMNI_CLUSTER_KEY="a" * 32, OMNI_CLUSTER_ADMIN_KEY="b" * 32)
        services = {"head": {"environment": env}}
        cluster.validate_env(services, "cascade", False)
        env["OMNI_LLM_API_ROUTE_SECRET"] = "c" * 32
        cluster.validate_env(services, "cascade", False)
        for key in ("a" * 32, "b" * 32, "short"):
            env["OMNI_LLM_API_ROUTE_SECRET"] = key
            with self.assertRaises(ValueError):
                cluster.validate_env(services, "cascade", False)

    def test_wireguard_and_local_docker_before_start(self):
        data = cfg.read(EXAMPLE)
        route = json.dumps([{"prefsrc": "10.78.0.2", "dev": "wg0"}])
        good = json.dumps([{"flags": ["UP"], "linkinfo": {"info_kind": "wireguard"}}])
        local = "unix:///var/run/docker.sock"
        with patch.dict(os.environ, DOCKER_HOST=local):
            with patch("subprocess.check_output", side_effect=[local, route, good]):
                cluster.check_network(data, "cascade", "b")
            for action in ("stop", "drain", "seal", "resume", "verify", "logs", "ps", "pull"):
                with patch("subprocess.check_output", return_value="ssh://other"), self.assertRaises(ValueError):
                    project().action(action, "all")
            for response in (["ssh://other"], [local, route, good.replace("wireguard", "ethernet")],
                             [local, route.replace("0.2", "0.3"), good], [local, route, good.replace("UP", "DOWN")]):
                with self.assertRaises(ValueError), patch("subprocess.check_output", side_effect=response):
                    cluster.check_network(data, "cascade", "b")

    def test_add_is_no_recreate_and_group_stop_requires_both_confirmations(self):
        proj = project(node="a")
        running = {k: "running" for k in proj.services}
        proj.verify_context = Mock(return_value=running)
        proj.run = Mock(return_value='{"services":{}}')
        with patch.object(cluster, "check_network"):
            proj.action("start", "voice")
        proj.run.assert_called_with("up", "-d", "--no-build", "--no-recreate", "--no-deps",
                                    "worker-voice-3", "worker-voice-4")
        proj.run.reset_mock()
        proj.execute = Mock(side_effect=[{}, ValueError("stale")])
        with self.assertRaises(ValueError):
            proj.action("stop", "voice")
        proj.run.assert_not_called()
        proj.execute = Mock(return_value={})
        proj.action("stop", "voice")
        self.assertEqual(proj.run.call_args_list[0].args, ("stop", "worker-voice-3", "worker-voice-4"))
        proj.verify_context.return_value = {"head": "running"}
        proj.execute.return_value = {"paused": True, "shutdown": True, "leases": []}
        proj.action("stop", "all")
        proj.execute.assert_called_with("head", "stop-head", "all")

    def test_head_loss_does_not_restart_or_take_over_a_live_generation(self):
        proj = project()
        proj.run = Mock()
        proj.execute = Mock(return_value={"paused": True, "shutdown": False, "leases": []})
        worker = {"worker-gate-1": "running"}
        for existing in (worker, {**worker, "head": "exited"}, {"head": "dead"}):
            proj.verify_context = Mock(return_value=existing)
            with patch.object(cluster, "check_network"), self.assertRaisesRegex(ValueError, "generation"):
                proj.action("start", "all")
        proj.verify_context = Mock(return_value={**worker, "head": "running"})
        with self.assertRaisesRegex(ValueError, "whole pipeline"):
            proj.action("stop", "all")
        proj.execute.assert_called_once_with("head", "status", "all")
        proj.run.assert_not_called()

    def test_worker_only_stop_checks_current_master_and_actual_boot(self):
        data = cfg.read(EXAMPLE)
        marker = dict(pid=4, start=99, profile="profile", generation="current", boot="boot",
                      node="b", pipeline="cascade", slot="ear", stage=0, replica=2, limit=1)
        active = cfg.digest(marker["boot"])
        state = dict(cluster_members=[active], cluster_sealed=[], deployment_id="current", cluster_profile="profile")
        with patch.object(cfg, "read", return_value=data), patch.object(cluster_ops, "REPORT") as report, \
                patch("omniduplex_native.inference_capacity.process_start", return_value=99), \
                patch.object(cluster_ops, "query", return_value=state):
            report.read_text.return_value = json.dumps(marker)
            check = lambda: cluster_ops.worker("cascade", "ear", "0", stopping=True)
            with self.assertRaises(ValueError):
                check()
            state["cluster_sealed"] = [active]
            self.assertEqual(check()["limit"], 1)
            state["deployment_id"] = "another"
            with self.assertRaises(ValueError):
                check()


class Agent(unittest.TestCase):
    project = "od-voice-cascade"
    target = {"profile": "cluster_cascade", "node": "a"}

    def setUp(self):
        self.calls = []
        self.rows = [{"service": f"worker-voice-{i}", "gpu": "1", "stage": str(i), "slot": "voice",
                      "pipeline": "cascade", "node": "a", "state": "running", "id": str(i)*64, "start": "now",
                      "project": self.project, "domain": "0"*64} for i in (3, 4)]

    def runner(self, args, timeout=5):
        self.calls.append(args)
        if args[0] == "inspect":
            return "\n".join(json.dumps(row) for row in self.rows)
        if args[0] == "ps":
            return "\n".join(row["id"] for row in self.rows)
        if args[0] == "exec":
            return json.dumps(dict(generation="e"*32, node="a", pipeline="cascade", slot="voice", stage=int(args[-1])))
        assert args[0] == "stop"

    def test_one_node_only_config(self):
        config = load_instances(ROOT / "deploy/native/node-agent-cluster.example.yaml")
        self.assertEqual(len(config), 2)
        with tempfile.TemporaryDirectory() as root:
            for node in ("a", "b"):
                path = Path(root) / "config"
                path.write_text(json.dumps({self.project: self.target,
                                            "od-other-minicpm-o": {"profile": "cluster_e2e", "node": node}}))
                with self.assertRaises(ValueError):
                    load_instances(path)

    def test_bounded_snapshot_and_verified_group_stop(self):
        sample = Mock(return_value=("unknown", []))
        collector = agent.Collector({self.project: self.target}, "host", 5, sample, runner=self.runner)
        collector.sample()
        data = json.loads(collector.views[self.project].payload)
        self.assertEqual(data["docker_status"], "ok")
        group, = data["placements"]
        self.assertNotIn(self.rows[0]["id"], json.dumps(group))
        self.assertNotIn("ready", json.dumps(group))
        target = dict(slot="voice", target=group["target"], generation="e"*32)
        for row in ({**target, "generation": "a"*32}, {**target, "target": "0"*64},
                    {**target, "command": "ignored"}):
            with self.assertRaises(ValueError):
                agent.stop(self.project, self.target, row, self.runner)
        self.assertFalse(any(call[0] == "stop" for call in self.calls))
        agent.stop(self.project, self.target, target, self.runner)
        self.assertEqual(self.calls[-1], ["stop", "--time", "120", "3"*64, "4"*64])
        self.rows[0]["node"] = "other"
        collector.sample()
        data = json.loads(collector.views[self.project].payload)
        self.assertEqual((data["docker_status"], data["placements"]), ("unknown", []))

    def test_one_gpu_sample_across_projects(self):
        projects = {self.project: self.target, "od-voice-minicpm-o": {"profile": "cluster_e2e", "node": "a"}}
        sample = Mock(return_value=("ok", [{"index": 0}]))
        collector = agent.Collector(projects, "host", 5, sample, runner=lambda args: "")
        collector.sample()
        sample.assert_called_once()
        self.assertEqual({json.loads(view.payload)["host_ref"] for view in collector.views.values()}, {"host"})


class Probe(unittest.IsolatedAsyncioTestCase):
    async def test_two_complete_responses_required(self):
        class WS:
            def __init__(self):
                self.events = [{"type": "session.updated", "session": {"model": "cascade"}}]
                self.sent = []

            async def send(self, raw):
                self.sent.append(json.loads(raw)["type"])

            async def recv(self):
                return json.dumps(self.events.pop(0))
        ws = WS()
        for rid in ("a", "b"):
            ws.events += [{"type": "response.output_audio.delta", "response_id": rid, "item_id": "item",
                           "delta": "AQAAAA==", "sample_rate_hz": 24000},
                          {"type": "response.done", "response": {"id": rid, "status": "completed"}}]
        await cluster_probe.cascade(ws, [b"00", b"11"], 1)
        self.assertEqual(ws.sent.count("playback.ack"), 2)
        self.assertEqual(ws.sent.count("response.create"), 2)
        self.assertEqual(ws.sent[-1], "session.close")
        ws = WS()
        ws.events += [{"type": "response.output_audio.delta", "response_id": "s", "item_id": "i",
                       "delta": "AAAAAA=="},
                      {"type": "response.done", "response": {"id": "s", "status": "completed"}}]
        with self.assertRaises(RuntimeError):
            await cluster_probe.cascade(ws, [b"00"], 1)
        ws = WS()
        ws.events.append({"type": "response.done", "response": {"id": "invalid", "status": "completed"}})
        with self.assertRaises(RuntimeError):
            await cluster_probe.cascade(ws, [b"00"], 1)


if __name__ == "__main__":
    unittest.main()
