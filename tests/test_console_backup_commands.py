"""Backup lifecycle and compatibility commands must share the API image."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
IMAGE = "registry.example/team/omniduplex-console-api:v1"


class ConsoleBackupCommands(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        scripts = self.root / "scripts"
        scripts.mkdir()
        for name in ("console.sh", "console.py", "console_backup.py", "build_env.py"):
            shutil.copyfile(ROOT / "scripts" / name, scripts / name)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text("""#!/usr/bin/env python3
import json, os, sys
with open(os.environ["BACKUP_TEST_LOG"], "a") as log:
    log.write(json.dumps({"args": sys.argv[1:], "prefix": os.environ["CONSOLE_IMAGE_PREFIX"],
                          "tag": os.environ["CONSOLE_TAG"]}) + "\\n")
""")
        docker.chmod(0o755)
        self.settings = "CONSOLE_REGISTRY=registry.example/team\nCONSOLE_TAG=v1\n"
        (self.root / ".env.build").write_text(self.settings)
        self.log = self.root / "docker.log"
        self.env = {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "BACKUP_TEST_LOG": str(self.log)}

    def invoke(self, action, *flags):
        self.log.unlink(missing_ok=True)
        result = subprocess.run(["sh", "scripts/console.sh", action, *flags],
                                cwd=self.root, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertTrue(all(c["prefix"] == "registry.example/team/" and c["tag"] == "v1" for c in calls))
        return [c["args"] for c in calls]

    def test_legacy_image_commands_need_no_deployment_config(self):
        self.assertEqual(self.invoke("backup-build"),
                         [["build", "-f", "Dockerfile.console", "--target", "api", "-t", IMAGE, "."]])
        self.assertEqual(self.invoke("backup-push"), [["push", IMAGE]])
        self.assertFalse((self.root / ".env.console").exists())
        self.assertFalse((self.root / "backups").exists())

    def test_backup_lifecycle_only_targets_backup_service(self):
        (self.root / ".env.console").write_text(self.settings)
        self.assertEqual(self.invoke("backup-pull"), [["pull", IMAGE]])
        base = ["compose", "-p", "omniduplex-console", "--env-file", ".env.console",
                "-f", "docker-compose.console.yml", "-f", "deploy/console/backup.yml"]
        for action, flags, expected in (
            ("backup-start", (), ["up", "-d", "--no-build", "--no-deps", "backup"]),
            ("backup-stop", (), ["stop", "backup"]),
            ("backup-status", (), ["ps", "-a", "backup"]),
            ("backup-now", (), ["run", "--rm", "--no-deps", "-T", "backup", "once"]),
            ("backup-logs", (), ["logs", "--tail", "100", "backup"]),
        ):
            with self.subTest(action=action, flags=flags):
                self.assertEqual(self.invoke(action, *flags), [base + expected])

    def test_start_uses_deployment_settings_and_never_builds(self):
        (self.root / ".env.build").write_text("CONSOLE_TAG=build-only\nPUSH=1\n")
        (self.root / ".env.console").write_text(
            self.settings + "CONSOLE_OMNI_NETWORK='omniduplex-node-agent_default'\n"
            "CONSOLE_PROVIDER_RESOLVER_HOST=true\nCONSOLE_AURA_HOST=false\n")
        self.env.update(CONSOLE_TAG="ambient", CONSOLE_REGISTRY="wrong", CONSOLE_AURA_HOST="1")
        self.assertEqual(self.invoke("pull"), [["pull", IMAGE], ["pull", IMAGE.replace("-api:", "-web:")]])
        calls = self.invoke("start")
        self.assertFalse(any(c[0] in ("build", "push") or "--build" in c for c in calls))
        self.assertTrue(any(c[0] == "network" and c[-1] == "omniduplex-node-agent_default" for c in calls))
        ups = [c for c in calls if "up" in c]
        self.assertEqual(len(ups), 2)
        for c in ups:
            self.assertIn("--no-build", c)
            self.assertIn("deploy/console/omni-network.yml", c)
            self.assertIn("deploy/console/provider-resolver-host.yml", c)
            self.assertNotIn("deploy/console/aura-host.yml", c)
        self.assertTrue(any(c[-3:] == ["alembic", "upgrade", "head"] for c in calls))

    def test_agent_probe_uses_container_credentials_and_project_paths(self):
        (self.root / ".env.console").write_text(self.settings)
        code = next(c[-1] for c in self.invoke("start") if "exec" in c and "OD_STAGE_CONTROLS" in c[-1])
        url = "http://agent:8187/projects/omniduplex-stages/v1/"
        env = dict(self.env)
        for key, path in [("OD_INFERENCE_MONITORS", "monitor/snapshot"), ("OD_STAGE_CONTROLS", "control")]:
            env[key] = json.dumps({"gpu": {"endpoint": url + path, "token": "private-value"}})
        (self.root / "httpx.py").write_text("""
from contextlib import nullcontext as ClientContext
class HTTPError(Exception): pass
def Client(**kwargs):
    assert not kwargs['trust_env'] and not kwargs['follow_redirects']
    return ClientContext(Mock())
class Mock:
    def stream(self, method, url, headers):
        assert headers['Authorization'] == 'Bearer private-value'
        print(method, url)
        if url.endswith('/snapshot'):
            raise HTTPError('private-value')
        self.status_code = 401
        return ClientContext(self)
""")
        result = subprocess.run(["python3", "-c", code], cwd=self.root, env=env,
                                check=True, capture_output=True, text=True)
        self.assertIn("GET " + url + "monitor/snapshot", result.stdout)
        self.assertIn("GET " + url + "control/health", result.stdout)
        self.assertIn("CONSOLE_OMNI_NETWORK", result.stdout)
        self.assertIn("HTTP 401", result.stdout)
        self.assertNotIn("private-value", result.stdout + result.stderr + code)

    def test_reject_duplicate_or_invalid_values_before_docker(self):
        for setting in ("CONSOLE_TAG=other", "CONSOLE_OMNI_NETWORK=bad name",
                        "CONSOLE_PROVIDER_RESOLVER_HOST=maybe", "CONSOLE_AURA_HOST=maybe"):
            (self.root / ".env.console").write_text(self.settings + setting + "\n")
            result = subprocess.run(["sh", "scripts/console.sh", "start"], cwd=self.root,
                                    env=self.env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(self.log.exists())

    def test_build_and_push_ignore_deployment_file(self):
        (self.root / ".env.console").write_text("CONSOLE_TAG=deploy-only\n")
        for key in ("CONSOLE_TAG", "CONSOLE_REGISTRY", "PUSH"):
            self.env.pop(key, None)
        self.assertEqual([c[0] for c in self.invoke("build")], ["build", "build"])
        self.assertEqual([c[0] for c in self.invoke("push")], ["push", "push"])
