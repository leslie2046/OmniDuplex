"""Exercise the real build scripts with a fake Docker CLI (no daemon/registry)."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = "testdify.njueai.cn:6000/leslie2046/"


class BuildAllTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        scripts = self.root / "scripts"
        scripts.mkdir()
        for name in ("build-all.sh", "unified.sh", "console.sh",
                     "console.py", "console_backup.py"):
            shutil.copyfile(ROOT / "scripts" / name, scripts / name)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text("""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["BUILD_TEST_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if os.environ.get("BUILD_TEST_FAIL") in args:
    sys.exit(9)
""")
        docker.chmod(0o755)
        self.log = self.root / "docker.log"
        self.env = {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                    "BUILD_TEST_LOG": str(self.log)}
        for key in ("PUSH", "BUILD_REGISTRY", "CONSOLE_REGISTRY", "IMAGE_REPOSITORY",
                    "IMAGE_TAG", "CONSOLE_TAG", "MONITOR_TAG", "CONTROL_TAG",
                    "MONITOR_IMAGE_PREFIX", "CONTROL_IMAGE_PREFIX", "OMNI_BASE_IMAGE",
                    "OMNI_SOURCE_COMMIT", "OMNI_WHEEL", "BUILD_TEST_FAIL"):
            self.env.pop(key, None)

    def invoke(self, **overrides):
        result = subprocess.run(["sh", "scripts/build-all.sh"], cwd=self.root,
                                env={**self.env, **overrides}, capture_output=True, text=True)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return result, calls

    def test_default_builds_six_without_deployment_configuration(self):
        result, calls = self.invoke()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("Images to build:"), 1)
        builds = [c for c in calls if c[0] == "build"]
        self.assertEqual(len(builds), 6)
        self.assertEqual([c[c.index("-t") + 1] for c in builds], [REGISTRY + name for name in (
            "omniduplex:0.34.0-native", "omniduplex-console-api:local",
            "omniduplex-console-web:local", "omniduplex-console-backup:local",
            "omniduplex-monitor:local", "omniduplex-stage-control:local")])
        self.assertTrue(any(c[:2] == ["run", "--rm"] for c in calls))
        self.assertFalse(any(c[0] in ("push", "compose") for c in calls))
        self.assertFalse(any(self.root.glob(".env.*")))

    def test_push_after_all_builds_and_explicit_tags(self):
        result, calls = self.invoke(PUSH="1", BUILD_REGISTRY="registry.example:5000/team",
                                   CONSOLE_TAG="v1", MONITOR_TAG="m2", CONTROL_TAG="c3")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        builds = [c for c in calls if c[0] == "build"]
        pushes = [c for c in calls if c[0] == "push"]
        self.assertEqual(len(pushes), 6)
        self.assertEqual(calls[-6:], pushes)
        self.assertEqual([c[1] for c in pushes], [c[c.index("-t") + 1] for c in builds])
        self.assertIn(["push", "registry.example:5000/team/omniduplex-console-backup:v1"], pushes)

    def test_build_failure_never_pushes(self):
        result, calls = self.invoke(PUSH="1", BUILD_TEST_FAIL="Dockerfile.monitor")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(c[0] == "push" for c in calls))
        self.assertFalse(any("Dockerfile.stage-control" in c for c in calls))

    def test_invalid_tag_rejected_before_docker(self):
        result, calls = self.invoke(CONTROL_TAG="bad tag")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(calls, [])

    def test_local_images(self):
        result, calls = self.invoke(BUILD_REGISTRY="")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        builds = [c for c in calls if c[0] == "build"]
        self.assertEqual(len(builds), 6)
        self.assertTrue(all("/" not in c[c.index("-t") + 1] for c in builds))
