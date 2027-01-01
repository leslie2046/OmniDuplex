import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins"))
from omniduplex_native import remote_asr as remote, stage_capacity_contract as contract

HEAD, WORKER = "10.97.0.1", "10.97.0.2"
PAIR = dict(OMNI_ASR_HEAD_IP=HEAD, OMNI_ASR_WORKER_IP=WORKER, OMNI_MASTER_PORT="29580",
            OMNI_CAPACITY_PROFILE="cascade_shared", OMNI_CAPACITY_PROJECT="test",
            OMNI_LOCAL_ASR_MODEL="Qwen/Qwen3-ASR-0.6B", _OD_ASR_PROFILE="fixture")


class RemoteAsr(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {**PAIR, "OMNI_ASR_ROLE": "head"})
        env.start()
        self.addCleanup(env.stop)

    def test_commands_change_only_native_addresses(self):
        for stage in ("none", "0", "1", "2", "3", "4"):
            argv = ["--stage-id", stage, "--omni-master-address", "127.0.0.1"]
            argv += (["--host", "127.0.0.1"] if stage == "none" else
                     ["--headless", "--omni-replica-address", "127.0.0.1"])
            os.environ["OMNI_ASR_ROLE"] = "worker" if stage == "0" else "head"
            remote.configure(argv)
            self.assertEqual(argv[3], HEAD)
            self.assertEqual(argv[-1], WORKER if stage == "0" else "127.0.0.1")
            os.environ["OMNI_ASR_ROLE"] = "head" if stage == "0" else "worker"
            with self.assertRaises(ValueError):
                remote.configure(argv)

    def test_never_pass_shared_memory_references_between_hosts(self):
        stage = {"stage_id": 0, "max_num_seqs": 1}
        other = {"stage_id": 3, "output_connectors": {"to_stage_4": "shared"}}
        config = {"stages": [other, stage]}
        with patch.dict(os.environ, OMNI_ASR_ROLE="local"):
            self.assertFalse(remote.prepare_stage(config))
            self.assertNotIn("mm_processor_cache_gb", stage)
        self.assertTrue(remote.prepare_stage(config))
        self.assertEqual(stage["mm_processor_cache_gb"], 0)
        self.assertNotIn("mm_processor_cache_gb", other)
        prior = remote.identity()
        stage["max_num_seqs"] = 2
        remote.prepare_stage(config)
        self.assertNotEqual(prior, remote.identity())
        stage.update(other, stage_id=0)
        with self.assertRaises(ValueError):
            remote.prepare_stage(config)

    def test_requires_tunnel_with_correct_source(self):
        for local, peer, role in ((HEAD, WORKER, "head"), (WORKER, HEAD, "worker")):
            os.environ["OMNI_ASR_ROLE"] = role
            for source, kind in ((local, "wireguard"), (peer, "wireguard"), (local, "veth")):
                replies = [json.dumps([{"dev": "wg0", "prefsrc": source}]),
                           json.dumps([{"flags": ["UP"], "linkinfo": {"info_kind": kind}}])]
                with patch("subprocess.check_output", side_effect=replies) as run:
                    if source == local and kind == "wireguard":
                        remote.check_network()
                    else:
                        with self.assertRaises(ValueError):
                            remote.check_network()
                    self.assertEqual(run.call_args_list[0].args[0][-1], peer)

    def test_only_expected_worker_can_claim_stage_zero_once(self):
        master = SimpleNamespace(deployment_id="new")
        response = contract.deployment_query_response(master)
        msg = {"stage_id": 0, "replica_bind_address": WORKER, "replica_id": -1}
        with patch.dict(os.environ, OMNI_ASR_ROLE="worker"):
            for key in ("OMNI_LOCAL_ASR_MODEL", "OMNI_CAPACITY_PROJECT", "OMNI_ASR_HEAD_IP", "_OD_ASR_PROFILE"):
                with patch.dict(os.environ, {key: "10.1.2.3"}), self.assertRaises(ValueError):
                    remote.check_master(response)
            with self.assertRaises(ValueError):
                remote.check_master({"deployment_id": "previous-image"})
            remote.check_master(response)
            remote.stamp(msg)
        for change in ({"deployment_id": "old"}, {"remote_asr": []}, {"stage_id": 1},
                       {"replica_bind_address": HEAD}, {"replica_id": 1}):
            self.assertFalse(remote.permit(master, {**msg, **change}, WORKER))
        for peer in (HEAD, None, "10.97.0.3"):
            self.assertFalse(remote.permit(master, msg, peer))
        self.assertTrue(remote.permit(master, {"stage_id": 2}, HEAD))
        self.assertFalse(remote.permit(master, {"stage_id": 2}, WORKER))
        self.assertTrue(remote.permit(master, msg, WORKER))
        self.assertFalse(remote.permit(master, msg, WORKER))

    def test_worker_verification_needs_current_scheduler_and_master(self):
        from omniduplex_native import inference_capacity
        master = SimpleNamespace(deployment_id="new")
        fetch = SimpleNamespace(fetch_deployment_id=lambda **kw: master.deployment_id)
        with tempfile.TemporaryDirectory() as tmp, patch.object(remote, "REPORT", Path(tmp)/"report"), \
                patch.dict(sys.modules, {"vllm_omni.engine.stage_engine_startup": fetch}), \
                patch.dict(os.environ, OMNI_ASR_ROLE="worker", OMNI_CAPACITY_SERVICE="asr",
                           _OD_ASR_GENERATION="new"):
            with self.assertRaises(FileNotFoundError):
                remote.verify_worker()
            inference_capacity.report_loaded(1, "stage")
            remote.verify_worker()
            with patch.object(inference_capacity, "process_start", return_value="reused"), self.assertRaises(ValueError):
                remote.verify_worker()
            master.deployment_id = "next"
            with self.assertRaises(ValueError):
                remote.verify_worker()


class Deployment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for path in ("docker-compose.stages.yml", "docker-compose.remote-asr.yml", "plugins"):
            (self.dir/path).symlink_to(ROOT/path)
        self.env = dict(PATH=os.environ["PATH"], OMNI_STAGE_DEPLOY_DIR=str(self.dir))

    def render(self, role, profile="cascade", **override):
        settings = {"OMNI_ASR_ROLE": role, **PAIR, **override}
        (self.dir/".env.pipeline").write_text("".join(f"{key}={value}\n" for key, value in settings.items()))
        return subprocess.run(["sh", "scripts/pipeline.sh", profile, "config"], cwd=ROOT, env=self.env,
                              capture_output=True, text=True)

    def test_invalid_layouts_rejected_before_compose(self):
        for role, changes in (("worker", {"OMNI_ASR_HEAD_IP": "0.0.0.0"}),
                              ("worker", {"OMNI_ASR_HEAD_IP": "127.0.0.1"}),
                              ("worker", {"OMNI_ASR_HEAD_IP": "8.8.8.8"}),
                              ("head", {"OMNI_ASR_WORKER_IP": HEAD}),
                              ("head", {"OMNI_ASR_HEAD_IP": ""}),
                              ("head", {"OMNI_MASTER_PORT": "65536"}),
                              ("head", {"profile": "cascade_judge_9b"}),
                              ("local", {}), ("typo", {})):
            with self.subTest(role=role, changes=changes):
                self.assertEqual(self.render(role, **changes).returncode, 2)

    @unittest.skipUnless(shutil.which("docker"), "Docker Compose required")
    def test_real_compose_only_enables_local_services(self):
        import re
        for role in ("head", "worker", "local"):
            settings = {"OMNI_ASR_HEAD_IP": "", "OMNI_ASR_WORKER_IP": ""} if role == "local" else {}
            result = self.render(role, OMNI_LLM_API_ROUTE_SECRET="head-only", **settings)
            self.assertEqual(result.returncode, 0, result.stderr)
            services = set(re.findall(r"^  ([\w-]+):$", result.stdout.split("services:\n", 1)[1].split("\nvolumes:")[0],
                                      flags=re.MULTILINE))
            expected = {"head", "judge", "llm", "talker", "code2wav", "asr-api", "llm-api", "tts-api", "webui"}
            if role == "worker":
                expected = {"asr"}
                self.assertNotIn("head-only", result.stdout)
                self.assertNotIn("depends_on:", result.stdout.split("\nvolumes:")[0])
            elif role == "local":
                expected.add("asr")
                self.assertNotIn("omniduplex_native.remote_asr", result.stdout)
            self.assertEqual(services, expected)
