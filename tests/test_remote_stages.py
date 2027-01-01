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
from omniduplex_native import remote_stages as remote, stage_capacity_contract as contract

HEAD, WORKER = "10.97.0.1", "10.97.0.2"
PAIR = dict(OMNI_NATIVE_HEAD_IP=HEAD, OMNI_NATIVE_WORKER_IP=WORKER, OMNI_MASTER_PORT="29580",
            OMNI_CAPACITY_PROFILE="cascade_shared", OMNI_CAPACITY_PROJECT="test",
            OMNI_LOCAL_ASR_MODEL="Qwen/Qwen3-ASR-0.6B", OMNI_REMOTE_STAGES="asr")


class RemoteStages(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {**PAIR, "OMNI_NATIVE_ROLE": "head",
                                      "_OD_REMOTE_PROFILES": '{"asr":"zero","llm":"two"}' })
        env.start()
        self.addCleanup(env.stop)

    def test_commands_change_only_native_addresses(self):
        os.environ["OMNI_REMOTE_STAGES"] = "asr,llm"
        for stage in ("none", "0", "1", "2", "3", "4"):
            argv = ["--stage-id", stage, "--omni-master-address", "127.0.0.1"]
            argv += (["--host", "127.0.0.1"] if stage == "none" else
                     ["--headless", "--omni-replica-address", "127.0.0.1"])
            os.environ["OMNI_NATIVE_ROLE"] = "worker" if stage in ("0", "2") else "head"
            remote.configure(argv)
            self.assertEqual(argv[3], HEAD)
            self.assertEqual(argv[-1], WORKER if stage in ("0", "2") else "127.0.0.1")
            os.environ["OMNI_NATIVE_ROLE"] = "head" if stage in ("0", "2") else "worker"
            with self.assertRaises(ValueError):
                remote.configure(argv)

    def test_never_pass_shared_memory_references_between_hosts(self):
        stage = {"stage_id": 0, "max_num_seqs": 1}
        other = {"stage_id": 3, "output_connectors": {"to_stage_4": "shared"}}
        config = {"stages": [other, stage]}
        with patch.dict(os.environ, OMNI_NATIVE_ROLE="local"):
            self.assertFalse(remote.prepare_stages(config))
            self.assertNotIn("mm_processor_cache_gb", stage)
        self.assertTrue(remote.prepare_stages(config))
        self.assertEqual(stage["mm_processor_cache_gb"], 0)
        self.assertNotIn("mm_processor_cache_gb", other)
        prior = remote.identity("asr")
        stage["max_num_seqs"] = 2
        remote.prepare_stages(config)
        self.assertNotEqual(prior, remote.identity("asr"))
        stage.update(other, stage_id=0)
        with self.assertRaises(ValueError):
            remote.prepare_stages(config)

    def test_requires_tunnel_with_correct_source(self):
        for local, peer, role in ((HEAD, WORKER, "head"), (WORKER, HEAD, "worker")):
            os.environ["OMNI_NATIVE_ROLE"] = role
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
        with patch.dict(os.environ, OMNI_NATIVE_ROLE="worker", OMNI_CAPACITY_SERVICE="asr"):
            for key in ("OMNI_LOCAL_ASR_MODEL", "OMNI_CAPACITY_PROJECT", "OMNI_NATIVE_HEAD_IP"):
                with patch.dict(os.environ, {key: "10.1.2.3"}), self.assertRaises(ValueError):
                    remote.check_master(response)
            with self.assertRaises(ValueError):
                remote.check_master({"deployment_id": "previous-image"})
            remote.check_master(response)
            remote.stamp(msg)
        for change in ({"deployment_id": "old"}, {"remote_stage": []}, {"stage_id": 1},
                       {"replica_bind_address": HEAD}, {"replica_id": 1}):
            self.assertFalse(remote.permit(master, {**msg, **change}, WORKER))
        for peer in (HEAD, None, "10.97.0.3"):
            self.assertFalse(remote.permit(master, msg, peer))
        self.assertTrue(remote.permit(master, {"stage_id": 2}, HEAD))
        self.assertFalse(remote.permit(master, {"stage_id": 2}, WORKER))
        self.assertTrue(remote.permit(master, msg, WORKER))
        self.assertFalse(remote.permit(master, msg, WORKER))

    def test_combined_placement_checks_each_effective_stage(self):
        os.environ["OMNI_REMOTE_STAGES"] = "asr,llm"
        master = SimpleNamespace(deployment_id="gen")
        stages = [{"stage_id": 0, "model": "asr"}, {"stage_id": 2, "model": "llm", "max_num_seqs": 2}]
        config = {"stages": stages}
        remote.prepare_stages(config)
        response = contract.deployment_query_response(master)
        for name, sid in (("llm", 2), ("asr", 0)):
            msg = {"stage_id": sid, "replica_bind_address": WORKER, "replica_id": -1}
            with patch.dict(os.environ, OMNI_NATIVE_ROLE="worker", OMNI_CAPACITY_SERVICE=name):
                with patch.dict(os.environ, OMNI_REMOTE_STAGES=name), self.assertRaises(ValueError):
                    remote.check_master(response)
                with patch.dict(stages[sid // 2], model="different"):
                    remote.prepare_stages(config)
                    with self.assertRaises(ValueError):
                        remote.check_master(response)
                # The other process can have a different local override.
                with patch.dict(stages[1 - sid // 2], max_num_seqs=1):
                    remote.prepare_stages(config)
                    remote.check_master(response)
                    remote.stamp(msg)
                with self.assertRaises(ValueError):
                    remote.stamp({"stage_id": 2 - sid})
            self.assertFalse(remote.permit(master, {**msg, "stage_id": 2 - sid}, WORKER))
            self.assertTrue(remote.permit(master, msg, WORKER))
            self.assertFalse(remote.permit(master, msg, WORKER))

    def test_llm_only_keeps_asr_cache_local(self):
        os.environ["OMNI_REMOTE_STAGES"] = "llm"
        asr = {"stage_id": 0, "mm_processor_cache_gb": 3}
        llm = {"stage_id": 2, "model": "llm"}
        remote.prepare_stages({"stages": [asr, llm]})
        self.assertEqual(asr["mm_processor_cache_gb"], 3)
        master = SimpleNamespace(deployment_id="llm-only")
        self.assertTrue(remote.permit(master, {"stage_id": 0}, HEAD))
        self.assertFalse(remote.permit(master, {"stage_id": 2}, HEAD))
        self.assertFalse(remote.permit(master, {"stage_id": 0}, WORKER))

    def test_worker_verification_needs_current_scheduler_and_master(self):
        from omniduplex_native import inference_capacity
        master = SimpleNamespace(deployment_id="new")
        fetch = SimpleNamespace(fetch_deployment_id=lambda **kw: master.deployment_id)
        with tempfile.TemporaryDirectory() as tmp, patch.object(remote, "REPORT", Path(tmp)/"report"), \
                patch.dict(sys.modules, {"vllm_omni.engine.stage_engine_startup": fetch}), \
                patch.dict(os.environ, OMNI_NATIVE_ROLE="worker", OMNI_CAPACITY_SERVICE="asr",
                           _OD_REMOTE_GENERATION="new"):
            with self.assertRaises(FileNotFoundError):
                remote.verify_worker("asr")
            inference_capacity.report_loaded(1, "stage")
            with self.assertRaises(ValueError):
                remote.verify_worker("llm")
            remote.verify_worker("asr")
            with patch.object(inference_capacity, "process_start", return_value="reused"), self.assertRaises(ValueError):
                remote.verify_worker("asr")
            master.deployment_id = "next"
            with self.assertRaises(ValueError):
                remote.verify_worker("asr")


class Deployment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for path in ("docker-compose.stages.yml", "docker-compose.remote-stages.yml", "plugins"):
            (self.dir/path).symlink_to(ROOT/path)
        self.env = dict(PATH=os.environ["PATH"], OMNI_STAGE_DEPLOY_DIR=str(self.dir))

    def render(self, role, profile="cascade", **override):
        settings = {"OMNI_NATIVE_ROLE": role, **PAIR, **override}
        (self.dir/".env.pipeline").write_text("".join(f"{key}={value}\n" for key, value in settings.items()))
        return subprocess.run(["sh", "scripts/pipeline.sh", profile, "config"], cwd=ROOT, env=self.env,
                              capture_output=True, text=True)

    def test_invalid_layouts_rejected_before_compose(self):
        for stages in ("", "judge", "talker", "llm,asr", "llm,llm", "asr,llm,judge", "asr-api"):
            with self.subTest(stages=stages):
                self.assertEqual(self.render("worker", OMNI_REMOTE_STAGES=stages).returncode, 2)
        self.assertEqual(self.render("head", OMNI_ASR_ROLE="head").returncode, 2)
        for role, changes in (("worker", {"OMNI_NATIVE_HEAD_IP": "0.0.0.0"}),
                              ("worker", {"OMNI_NATIVE_HEAD_IP": "127.0.0.1"}),
                              ("worker", {"OMNI_NATIVE_HEAD_IP": "8.8.8.8"}),
                              ("head", {"OMNI_NATIVE_WORKER_IP": HEAD}),
                              ("head", {"OMNI_NATIVE_HEAD_IP": ""}),
                              ("head", {"OMNI_MASTER_PORT": "65536"}),
                              ("head", {"profile": "cascade_judge_9b"}),
                              ("local", {}), ("typo", {})):
            with self.subTest(role=role, changes=changes):
                self.assertEqual(self.render(role, **changes).returncode, 2)

    @unittest.skipUnless(shutil.which("docker"), "Docker Compose required")
    def test_real_compose_only_enables_local_services(self):
        import re
        all_services = {"head", "asr", "judge", "llm", "talker", "code2wav", "asr-api", "llm-api", "tts-api", "webui"}
        for selection in ("", "asr", "llm", "asr,llm"):
            remote_services = set(selection.split(",")) if selection else set()
            for role in (("head", "worker") if selection else ("local",)):
                with self.subTest(selection=selection, role=role):
                    settings = {} if selection else {"OMNI_NATIVE_HEAD_IP": "", "OMNI_NATIVE_WORKER_IP": ""}
                    result = self.render(role, OMNI_LLM_API_ROUTE_SECRET="head-only", OMNI_REMOTE_STAGES=selection,
                                         **settings)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    config = result.stdout.split("services:\n", 1)[1].split("\nvolumes:")[0]
                    services = set(re.findall(r"^  ([\w-]+):$", config, flags=re.MULTILINE))
                    expected = remote_services if role == "worker" else all_services - remote_services
                    self.assertEqual(services, expected)
                    if role == "worker":
                        self.assertNotIn("head-only", result.stdout)
                        self.assertNotIn("depends_on:", config)
                    if role == "local":
                        self.assertNotIn("omniduplex_native.remote_stages", result.stdout)
