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
        for name in ("build-all.sh", "_unified.sh", "build_env.py", "console.sh",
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
                    "IMAGE_TAG", "CONSOLE_TAG", "NODE_AGENT_TAG",
                    "MONITOR_IMAGE_PREFIX", "CONTROL_IMAGE_PREFIX", "OMNI_BASE_IMAGE",
                    "OMNI_SOURCE_COMMIT", "OMNI_WHEEL", "BUILD_TEST_FAIL"):
            self.env.pop(key, None)

    def invoke(self, **overrides):
        result = subprocess.run(["sh", "scripts/build-all.sh"], cwd=self.root,
                                env={**self.env, **overrides}, capture_output=True, text=True)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return result, calls

    def test_default_builds_four_without_deployment_configuration(self):
        result, calls = self.invoke()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("Images to build:"), 1)
        builds = [c for c in calls if c[0] == "build"]
        self.assertEqual(len(builds), 4)
        self.assertIn("OMNI_BASE_IMAGE=vllm/vllm-omni:v0.36.0", builds[0])
        self.assertIn("OMNI_SOURCE_COMMIT=", builds[0])
        self.assertIn("OMNI_PACKAGE_SOURCE=base", builds[0])
        self.assertEqual([c[c.index("-t") + 1] for c in builds], [REGISTRY + name for name in (
            "omniduplex:0.36.0-native", "omniduplex-console-api:v1",
            "omniduplex-console-web:v1",
            "omniduplex-node-agent:v1")])
        self.assertTrue(any(c[:2] == ["run", "--rm"] for c in calls))
        self.assertFalse(any(c[0] in ("push", "compose") for c in calls))
        self.assertFalse(any(self.root.glob(".env.*")))

    def test_push_after_all_builds_and_explicit_tags(self):
        result, calls = self.invoke(PUSH="1", BUILD_REGISTRY="registry.example:5000/team",
                                   CONSOLE_TAG="v1", NODE_AGENT_TAG="a2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        builds = [c for c in calls if c[0] == "build"]
        pushes = [c for c in calls if c[0] == "push"]
        self.assertEqual(len(pushes), 4)
        self.assertEqual(calls[-4:], pushes)
        self.assertEqual([c[1] for c in pushes], [c[c.index("-t") + 1] for c in builds])
        self.assertIn(["push", "registry.example:5000/team/omniduplex-console-api:v1"], pushes)

    def test_build_failure_never_pushes(self):
        result, calls = self.invoke(PUSH="1", BUILD_TEST_FAIL="Dockerfile.node-agent")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(c[0] == "push" for c in calls))
        self.assertFalse(any("Dockerfile.stage-control" in c for c in calls))

    def test_invalid_tag_rejected_before_docker(self):
        result, calls = self.invoke(NODE_AGENT_TAG="bad tag")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(calls, [])

    def test_local_images(self):
        result, calls = self.invoke(BUILD_REGISTRY="")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        builds = [c for c in calls if c[0] == "build"]
        self.assertEqual(len(builds), 4)
        self.assertTrue(all("/" not in c[c.index("-t") + 1] for c in builds))

    def test_single_native_build_uses_build_registry(self):
        (self.root / ".env.build").write_text(
            "BUILD_REGISTRY=custom.example/team/\nIMAGE_TAG=demo\nPUSH=0\n")
        subprocess.run(["python3", "scripts/build_env.py", "scripts/_unified.sh", "build"],
                       cwd=self.root, env=self.env, check=True, capture_output=True)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual([c[c.index("-t")+1] for c in calls if c[0] == "build"],
                         ["custom.example/team/omniduplex:demo"])
        self.assertFalse(any(c[0] == "push" for c in calls))
