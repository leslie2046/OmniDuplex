"""CPU-only orchestration tests: never talk to a real Docker engine."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import _host_lifecycle as lifecycle

AGENT = ("sh", "scripts/pipeline.sh", "agent")
CONSOLE = ("sh", "scripts/console.sh")
PIPE = ("sh", "scripts/pipeline.sh", "cascade")


class HealthTests(unittest.TestCase):
    def test_health_checker_waits_for_defined_probe_and_refuses_bad_state(self):
        cid="a"*64
        now=[0]
        def clock():return now[0]
        def sleep(n):now[0]+=n
        with patch.object(lifecycle,"docker",side_effect=[cid,"running|starting",cid,"running|healthy"]):
            lifecycle.wait_healthy("test",{"agent"},clock=clock,sleep=sleep)
        self.assertEqual(now[0],2)
        with patch.object(lifecycle,"docker",side_effect=[cid,"running|unhealthy"]):
            with self.assertRaisesRegex(ValueError,"not healthy"):
                lifecycle.wait_healthy("test",{"agent"},clock=clock,sleep=sleep)
        with patch.object(lifecycle,"docker",return_value=cid+"\\n"+cid):
            with self.assertRaisesRegex(ValueError,"Ambiguous"):
                lifecycle.wait_healthy("test",{"agent"},clock=clock,sleep=sleep)


class HostLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for p in (".env.pipeline", ".env.console"):
            (self.root / p).touch()
        (self.root / "deploy/native").mkdir(parents=True)
        (self.root / "deploy/native/node-agent.yaml").write_text('{"my-node":{"profile":"cascade_shared","environment":{"OMNI_PORT":"8091"}}}')
        self.commands = []
        self.running = False
        self.other = False
        self.profile_mismatch = False
        self.agent = set()
        self.console = set()
        self.host = "unix:///var/run/docker.sock"
        self.oneoff = False
        self.health_failure = None
        self.health_checks = []
        self.project = "omniduplex-stages"
        self.profile = "cascade"
        self.fail = None
        for p in (patch.object(lifecycle, "ROOT", self.root),
                  patch.object(lifecycle, "docker", self.docker),
                  patch.object(lifecycle, "run", self.run_command),
                  patch.object(lifecycle, "wait_healthy", self.wait_healthy),
                  patch.dict(os.environ, {}, clear=True)):
            p.start()
            self.addCleanup(p.stop)

    def docker(self, *args):
        if args[0] == "context":
            return self.host
        assert args[0] == "ps", args
        label = args[args.index("--filter") + 1]
        mode = "cascade_judge_9b" if self.profile in ("cascade","cascade_judge_9b") else self.profile
        shared = "1" if self.profile == "cascade" else "0"
        if label == "label=io.omniduplex.stage-profile":
            rows = [f"{self.project}|{mode}|{shared}"] if self.running else []
            if self.other:
                rows.append("other-node|e2e|0")
            return "\n".join(rows)
        if label.endswith("=omniduplex-console"):
            return "\n".join([s+"|False" for s in sorted(self.console)]+(["api|True"] if self.oneoff else []))
        if label.endswith("=omniduplex-node-agent"):
            return "\n".join(s+"|False" for s in sorted(self.agent))
        if label.endswith("=" + self.project):
            if self.profile_mismatch:
                return f"{self.project}|unknown|0"
            return f"{self.project}|{mode}|{shared}" if self.running else ""
        raise AssertionError(args)

    def wait_healthy(self, project, services):
        self.health_checks.append((project, services))
        if project == self.health_failure:
            raise ValueError("unhealthy")

    def run_command(self, *args, **kwargs):
        self.commands.append(args)
        if args == self.fail:
            raise subprocess.CalledProcessError(7, args)
        return ""

    def invoke(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return lifecycle.main(list(args))

    def active(self):
        self.running = True
        self.agent = {"agent"}
        self.console = {"api","web","db"}

    def test_start_order_and_repeat_is_read_only(self):
        self.assertEqual(self.invoke("start"), 0)
        self.assertEqual(self.commands,[CONSOLE+("check",),PIPE+("ps",),AGENT+("start",),CONSOLE+("start",),PIPE+("start",),PIPE+("verify",)])
        self.commands.clear()
        self.active()
        self.assertEqual(self.invoke("start"), 0)
        self.assertEqual(self.commands,[CONSOLE+("check",),PIPE+("ps",),PIPE+("verify",)])

    def test_stop_requires_drain_and_reverses_dependency_order(self):
        self.active()
        self.assertEqual(self.invoke("stop"), 2)
        self.assertEqual(self.commands,[])
        self.assertEqual(self.invoke("stop","--drained"),0)
        self.assertEqual(self.commands,[PIPE+("stop",),CONSOLE+("stop",),AGENT+("stop",)])

    def test_upgrade_pre_pulls_all_and_uses_existing_mutable_lifecycle(self):
        self.active()
        self.assertEqual(self.invoke("upgrade","--drained"),0)
        self.assertEqual(self.commands,[CONSOLE+("check",),PIPE+("ps",),AGENT+("pull",),CONSOLE+("pull",),PIPE+("pull",),
            AGENT+("upgrade",),CONSOLE+("upgrade",),PIPE+("upgrade",),PIPE+("verify",)])
        self.commands.clear()
        os.environ["OMNI_CONFIRM_DRAINED"]="1"
        self.assertEqual(self.invoke("upgrade","--drained"),2)
        self.assertEqual(self.commands,[])

    def test_fail_fast_without_shared_side_effect(self):
        self.active()
        self.fail = PIPE+("pull",)
        self.assertEqual(self.invoke("upgrade","--drained"),7)
        self.assertEqual(self.commands,[CONSOLE+("check",),PIPE+("ps",),AGENT+("pull",),CONSOLE+("pull",),PIPE+("pull",)])
        self.commands.clear()
        self.fail = PIPE+("stop",)
        self.assertEqual(self.invoke("stop","--drained"),7)
        self.assertEqual(self.commands,[PIPE+("stop",)])

    def test_reject_multiple_projects_remote_and_profile_mismatch(self):
        self.other=True
        self.assertEqual(self.invoke("start"),2)
        self.other=False
        self.host="ssh://other-host"
        self.assertEqual(self.invoke("stop","--drained"),2)
        self.host="unix:///var/run/docker.sock"
        self.profile_mismatch=True
        self.assertEqual(self.invoke("upgrade","--drained"),2)
        self.assertEqual(self.commands,[])

    def test_instance_keeps_registered_selector_and_profile(self):
        self.project="my-node"
        self.assertEqual(self.invoke("start","--instance","my-node"),0)
        self.assertEqual(self.commands[-2],("sh","scripts/pipeline.sh","instance","my-node","start"))
        self.commands.clear()
        self.assertEqual(self.invoke("start","--instance","missing"),2)
        self.assertEqual(self.invoke("start","e2e","--instance","my-node"),2)
        self.assertEqual(self.commands,[])

    def test_e2e_and_partial_running_never_implicitly_recreate(self):
        self.project="omniduplex-unified"
        self.profile="e2e"
        self.active()
        self.assertEqual(self.invoke("start","e2e"),0)
        self.assertEqual(self.commands[-1],("sh","scripts/pipeline.sh","e2e","verify"))
        self.assertNotIn(("sh","scripts/pipeline.sh","e2e","start"),self.commands)
        self.commands.clear()
        self.console={"db"}
        self.assertEqual(self.invoke("start","e2e"),2)
        self.assertEqual(self.commands,[])

    def test_partial_console_and_failed_preflight_do_not_mutate(self):
        self.console={"db"}
        self.assertEqual(self.invoke("start"),2)
        self.assertEqual(self.commands,[])
        self.console=set()
        self.fail=PIPE+("ps",)
        self.assertEqual(self.invoke("start"),7)
        self.assertEqual(self.commands,[CONSOLE+("check",),PIPE+("ps",)])

    def test_existing_project_override_is_retained(self):
        os.environ["OMNI_PROJECT"]="local-voice"
        self.project="local-voice"
        self.active()
        self.assertEqual(self.invoke("stop","--drained"),0)
        self.assertEqual(self.commands[0],PIPE+("stop",))
        # Explicit instance mapping supersedes the ambient OMNI_PROJECT.
        self.commands.clear()
        self.project="my-node"
        self.assertEqual(self.invoke("start","--instance","my-node"),0)
        self.assertEqual(self.commands[-1],("sh","scripts/pipeline.sh","instance","my-node","verify"))

    def test_backup_and_oneoff_block_db_lifecycle(self):
        self.active()
        self.console.add("backup")
        self.assertEqual(self.invoke("stop","--drained"),2)
        self.assertEqual(self.invoke("upgrade","--drained"),2)
        self.assertEqual(self.commands,[])
        self.console.remove("backup")
        self.oneoff=True
        self.assertEqual(self.invoke("stop","--drained"),2)
        self.assertEqual(self.commands,[])

    def test_dependency_health_stops_start_before_console_or_pipeline(self):
        self.health_failure="omniduplex-node-agent"
        self.assertEqual(self.invoke("start"),2)
        self.assertEqual(self.commands,[CONSOLE+("check",),PIPE+("ps",),AGENT+("start",)])
        self.commands.clear()
        self.health_failure="omniduplex-console"
        self.assertEqual(self.invoke("start"),2)
        self.assertEqual(self.commands,[CONSOLE+("check",),PIPE+("ps",),AGENT+("start",),CONSOLE+("start",)])

    def test_remote_asr_does_not_start_or_upgrade_co_located_services(self):
        for key in ("OMNI_ASR_ROLE", "OMNI_NATIVE_ROLE"):
            (self.root / ".env.pipeline").write_text(f"{key}=worker\n")
            self.assertEqual(self.invoke("start"), 2)
            self.assertEqual(self.invoke("upgrade", "--drained"), 2)
            self.assertEqual(self.commands, [])

    def test_missing_env_and_stopped_upgrade_fail_before_mutation(self):
        self.assertEqual(self.invoke("upgrade","--drained"),2)
        self.assertEqual(self.commands,[])
        (self.root / ".env.console").unlink()
        self.assertEqual(self.invoke("start"),2)
        self.assertEqual(self.commands,[])


if __name__ == "__main__":
    unittest.main()
