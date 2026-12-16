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
        for name in ("console.sh", "console.py", "console_backup.py"):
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
        self.log = self.root / "docker.log"
        self.env = {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "BACKUP_TEST_LOG": str(self.log)}

    def invoke(self, action, *flags):
        self.log.unlink(missing_ok=True)
        result = subprocess.run(["sh", "scripts/console.sh", action, "--registry",
                                 "registry.example/team", "--tag", "v1", *flags],
                                cwd=self.root, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertTrue(all(c["prefix"] == "registry.example/team/" and c["tag"] == "v1" for c in calls))
        return [c["args"] for c in calls]

    def test_legacy_image_commands_need_no_deployment_config(self):
        self.assertEqual(self.invoke("backup-build"),
                         [["build", "-f", "Dockerfile.console", "--target", "api", "-t", IMAGE, "."]])
        self.assertEqual(self.invoke("backup-push"), [["push", IMAGE]])
        self.assertEqual(self.invoke("backup-pull"), [["pull", IMAGE]])
        self.assertFalse((self.root / ".env.console").exists())
        self.assertFalse((self.root / "backups").exists())

    def test_backup_lifecycle_only_targets_backup_service(self):
        (self.root / ".env.console").touch()
        base = ["compose", "-p", "omniduplex-console", "--env-file", ".env.console",
                "-f", "docker-compose.console.yml", "-f", "deploy/console/backup.yml"]
        for action, flags, expected in (
            ("backup-start", ("--skip-build",), ["up", "-d", "--no-build", "--no-deps", "backup"]),
            ("backup-start", (), ["up", "-d", "--build", "--no-deps", "backup"]),
            ("backup-stop", (), ["stop", "backup"]),
            ("backup-status", (), ["ps", "-a", "backup"]),
            ("backup-now", (), ["run", "--rm", "--no-deps", "-T", "backup", "once"]),
            ("backup-logs", (), ["logs", "--tail", "100", "backup"]),
        ):
            with self.subTest(action=action, flags=flags):
                self.assertEqual(self.invoke(action, *flags), [base + expected])
