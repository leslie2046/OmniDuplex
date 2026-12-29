"""Local/CI guard for event routing, stable job gates and pinned-source safety."""
import fnmatch
import importlib.util
import itertools
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
CURRENT = {
    "console-backup", "console-design", "loki-diagnostics", "monitor-docker-health",
    "native-api-transport", "node-agent", "realtime-acceptance", "realtime-performance",
}
# Representative routing; do not assert an Android workflow before its PR merges.


def read(name):
    return yaml.load((WORKFLOWS / (name + ".yml")).read_text(), Loader=yaml.BaseLoader)


def routed(path):
    return {name for name in CURRENT if any(fnmatch.fnmatchcase(path, pattern)
            for pattern in read(name)["on"]["pull_request"]["paths"])}


class Policy(unittest.TestCase):
    def test_triggers(self):
        for name in CURRENT:
            on = read(name)["on"]
            self.assertEqual(on["push"]["branches"], ["main"], name)
            self.assertEqual(on["push"]["paths"], on["pull_request"]["paths"], name)

    def test_existing_representative_paths(self):
        cases = {
            "docs/CONSOLE.md": {"console-design"},
            "console/src/playground.tsx": {"console-design"},
            "console/backend/app/gateway.py": {"console-design", "console-backup", "realtime-acceptance"},
            "console/backend/app/providers/test.yaml": {"console-design", "console-backup", "native-api-transport"},
            "plugins/omniduplex_native/api_tts.py": {"console-design", "native-api-transport"},
            "scripts/node_agent.py": {"node-agent", "monitor-docker-health"},
            "scripts/realtime-acceptance.py": {"node-agent", "native-api-transport", "realtime-acceptance", "realtime-performance"},
            "docs/design/console/index.html": {"console-design"},
            "android-sdk/src/main/Fake.kt": set(),
            ".github/ci/materialize-native-pin.py": {"native-api-transport", "realtime-acceptance", "node-agent"},
        }
        for path, expected in cases.items():
            self.assertEqual(routed(path), expected, path)
        for name in CURRENT:
            self.assertIn(name, routed(".github/workflows/" + name + ".yml"))

    def test_stable_frontend_gate(self):
        jobs = read("console-design")["jobs"]
        self.assertNotIn("needs", jobs["users-visual"])
        self.assertNotIn("needs", jobs["verify-tests"])
        self.assertEqual(jobs["verify-tests"]["runs-on"], "windows-latest")
        self.assertEqual(jobs["users-visual"]["runs-on"], "ubuntu-24.04")
        self.assertCountEqual(jobs["verify"]["needs"], ["users-visual", "verify-tests"])
        self.assertEqual(jobs["verify"]["if"], "${{ always() }}")
        script = jobs["verify"]["steps"][0]["run"]
        for a, b in itertools.product(("success", "failure", "cancelled", "skipped"), repeat=2):
            result = subprocess.run(["sh", "-e", "-c", script],
                    env={**os.environ, "VISUAL_RESULT": a, "VERIFY_RESULT": b})
            self.assertEqual(result.returncode == 0, a == b == "success", (a, b))

    def test_node_agent_scope_preserves_required_job(self):
        spec = importlib.util.spec_from_file_location("scope", ROOT / ".github/ci/node-agent-scope.py")
        scope = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scope)
        for paths in ([], ["scripts/node_agent.py"], ["scripts/realtime-acceptance.py", "scripts/build-all.sh"],
                      [".github/workflows/node-agent.yml"], [".github/ci/node-agent-scope.py"], ["scripts/new.py"]):
            self.assertTrue(scope.needs_agent(paths), paths)
        for path in ("scripts/realtime-acceptance.py", "scripts/realtime_acceptance_tools.py",
                     "scripts/realtime-tts-performance.py", "scripts/realtime_test_config.py"):
            self.assertFalse(scope.needs_agent([path]), path)
        self.assertTrue(scope.needs_agent(scope.changed_paths("invalid")))
        jobs = read("node-agent")["jobs"]
        self.assertNotIn("if", jobs["agent"])
        self.assertEqual(sum(step.get("if") == "steps.scope.outputs.run_agent != 'false'"
                             for step in jobs["agent"]["steps"]), 4)

    def test_pinned_source_cache_allowlist(self):
        spec = importlib.util.spec_from_file_location("pin", ROOT / ".github/ci/materialize-native-pin.py")
        pin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pin)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with self.assertRaises(ValueError):
                pin.materialize("invalid", root, root, ["engine/duplex_orchestrator.py"])
            with self.assertRaises(ValueError):
                pin.materialize("a"*40, root, root, ["../secret"])
            (root/"config").write_text("untrusted")
            with self.assertRaises(ValueError):
                pin.cache_files(root)
        self.assertIn("entrypoints/duplex/serving.py", pin.ALLOWLIST)

        # Local Git fixture: a pack hit must use the same commit content, and
        # a corrupted pack must fail before exposed files are returned.
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            repo = root / "repo"
            repo.mkdir()
            pin.git(repo, "init", "-q")
            path = "engine/duplex_orchestrator.py"
            source = repo / "vllm_omni" / path
            source.parent.mkdir(parents=True)
            source.write_text("# pinned fixture\n")
            pin.git(repo, "add", ".")
            pin.git(repo, "-c", "user.name=CI Fixture", "-c", "user.email=ci@example.invalid",
                    "commit", "-qm", "fixture")
            sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            pin.OFFICIAL = repo.as_uri()
            cache = root / "cache"
            pin.materialize(sha, root / "cold", cache, [path])
            pin.OFFICIAL = "file:///nonexistent-upstream"
            pin.materialize(sha, root / "warm", cache, [path])
            self.assertEqual((root/"cold"/"vllm_omni"/path).read_bytes(),
                             (root/"warm"/"vllm_omni"/path).read_bytes())
            pack = next(cache.glob("*.pack"))
            data = bytearray(pack.read_bytes())
            data[len(data)//2] ^= 1
            pack.write_bytes(data)
            with self.assertRaises(subprocess.CalledProcessError):
                pin.materialize(sha, root / "corrupted", cache, [path])
            self.assertFalse((root/"corrupted"/"vllm_omni"/path).exists())


if __name__ == "__main__":
    unittest.main()
