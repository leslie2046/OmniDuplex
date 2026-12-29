"""Exercise Console stop against actual Docker ownership, not Compose overlays."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "omniduplex-console"
RELAY = PROJECT + "-stage-relay"


def row(digit, name, project=PROJECT, service="", oneoff="False"):
    return [digit * 64, name, project, service, oneoff]


class ConsoleStopTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        scripts = self.root / "scripts"
        scripts.mkdir()
        for name in ("console.sh", "console.py", "console_backup.py", "image_upgrade.py"):
            shutil.copyfile(ROOT / "scripts" / name, scripts / name)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text("""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["STOP_TEST_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[0] == "ps":
    selector = args[args.index("--filter") + 1]
    if os.environ.get("STOP_TEST_FAIL") == "ps":
        sys.exit(8)
    rows = json.loads(os.environ["STOP_TEST_PROJECT" if selector.startswith("label=")
                               else "STOP_TEST_RELAY"])
    for row in rows:
        if "--no-trunc" in args and "-a" in args:
            row = [row[0], row[3], row[4]]
        print("\\t".join(row))
elif args[0] == "pull" and os.environ.get("STOP_TEST_FAIL") == "pull":
    sys.exit(7)
elif args[:2] == ["image", "inspect"]:
    print("sha256:" + "1" * 64)
elif args[:2] == ["container", "inspect"]:
    print("sha256:" + os.environ["DEPLOYED_IMAGE"] * 64)
elif args[0] == "stop" and os.environ.get("STOP_TEST_FAIL") == "stop":
    sys.exit(9)
""")
        docker.chmod(0o755)
        self.log = self.root / "docker.log"
        self.env = {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "STOP_TEST_LOG": str(self.log)}
        self.env.pop("STOP_TEST_FAIL", None)

    def invoke(self, project=(), relay=(), fail="", flags=(), action="stop", image="1"):
        self.log.unlink(missing_ok=True)
        result = subprocess.run(["sh", "scripts/console.sh", action, *flags],
            cwd=self.root, env={**self.env, "STOP_TEST_PROJECT": json.dumps(project),
                               "STOP_TEST_RELAY": json.dumps(relay), "STOP_TEST_FAIL": fail,
                               "DEPLOYED_IMAGE": image},
            capture_output=True, text=True)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        return result, calls

    def test_stops_optional_overlays_and_legacy_relay_before_database(self):
        rows = [row("1", PROJECT + "-db-1", service="db"),
                row("2", PROJECT + "-api-1", service="api"),
                row("3", PROJECT + "-web-1", service="web"),
                row("4", PROJECT + "-provider-resolver-host-1", service="provider-resolver-host"),
                row("5", PROJECT + "-optional-sidecar-1", service="optional-sidecar"),
                row("6", PROJECT + "-backup-1", service="backup"),
                row("7", PROJECT + "-api-run-task", service="api", oneoff="True")]
        result, calls = self.invoke(rows, [row("8", RELAY, project="", oneoff="")])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c[0] for c in calls], ["ps", "ps", "stop", "stop"])
        self.assertEqual(calls[2], ["stop", *[x * 64 for x in "23458"]])
        self.assertEqual(calls[3], ["stop", "1" * 64])
        self.assertFalse((self.root / ".env.console").exists())

    def test_only_owned_containers_and_deduplication(self):
        duplicate = row("1", RELAY, service="stage-relay")
        result, calls = self.invoke([duplicate, row("2", "inference", "omniduplex-stages", "head"),
            row("3", "monitor", "omniduplex-monitor", "monitor")],
            [duplicate, row("4", RELAY, "foreign-project"), row("5", RELAY + "-other", "")])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c for c in calls if c[0] == "stop"], [["stop", "1" * 64]])

    def test_empty_project_is_idempotent(self):
        result, calls = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c[0] for c in calls], ["ps", "ps"])

    def test_listing_failure_does_not_stop_anything(self):
        result, calls = self.invoke(fail="ps")
        self.assertEqual(result.returncode, 8)
        self.assertEqual([c[0] for c in calls], ["ps"])

    def test_stop_failure_propagates_without_stopping_database(self):
        result, calls = self.invoke([row("1", PROJECT + "-db-1", service="db"),
                                     row("2", PROJECT + "-api-1", service="api")], fail="stop")
        self.assertEqual(result.returncode, 9)
        self.assertEqual([c for c in calls if c[0] == "stop"], [["stop", "2" * 64]])

    def test_upgrade_restarts_only_after_a_successful_pull_of_changed_images(self):
        (self.root / ".env.console").touch()
        rows = [row("1", PROJECT + "-api-1", service="api"),
                row("2", PROJECT + "-backup-1", service="backup")]
        for image, fail, status, expected in (
            ("1", "", 0, ["pull", "pull"]),
            ("2", "pull", 7, ["pull"]),
            ("2", "stop", 9, ["pull", "pull", "stop"]),
            ("2", "", 0, ["pull", "pull", "stop", "up", "up"]),
        ):
            with self.subTest(image=image, fail=fail):
                result, calls = self.invoke(rows, fail=fail, action="upgrade", image=image)
                self.assertEqual(result.returncode, status, result.stderr)
                steps = [c[0] if c[0] in ("pull", "stop") else "up" for c in calls
                         if c[0] in ("pull", "stop") or "up" in c]
                self.assertEqual(steps, expected)
                for call in calls:
                    if call[0] == "stop":
                        self.assertEqual(call, ["stop", "1" * 64])

    def test_upgrade_pulls_without_starting_an_undeployed_console(self):
        (self.root / ".env.console").touch()
        result, calls = self.invoke(action="upgrade")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c[0] for c in calls], ["compose", "pull", "pull", "ps"])
