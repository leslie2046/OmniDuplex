"""Keep the required agent job, skipping only known isolated acceptance scripts."""
import fnmatch
import os
import re
import subprocess

ISOLATED = (
    "scripts/realtime-acceptance.py", "scripts/realtime_acceptance_*.py",
    "scripts/realtime-performance.py", "scripts/realtime-asr-performance.py",
    "scripts/realtime-tts-performance.py", "scripts/realtime-vad-performance.py",
    "scripts/realtime-llm-performance.py", "scripts/realtime_test_config.py",
    "scripts/realtime_fault_provider_fixture.py", "scripts/realtime_r01_provider_fixture.py",
    "scripts/realtime-r01-catalog-fixture.py",
)


def needs_agent(paths):
    # Unknown, empty, mixed or changed CI files always run the original suite.
    return not paths or any(not any(fnmatch.fnmatchcase(p, pattern)
                  for pattern in ISOLATED) for p in paths)


def changed_paths(base):
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        return []
    try:
        result = subprocess.run(["git", "diff", "--name-only", "--no-renames", "-z",
                                 base, "HEAD", "--"], check=True, capture_output=True)
        return [p.decode("utf-8") for p in result.stdout.split(b"\0") if p]
    except (OSError, ValueError, subprocess.CalledProcessError):
        return []


if __name__ == "__main__":
    paths = changed_paths(os.environ.get("COMPARE_BASE", ""))
    run_agent = needs_agent(paths)
    print("Node Agent scope:", "full suite" if run_agent else "only isolated Realtime acceptance/performance scripts changed")
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write(f"run_agent={str(run_agent).lower()}\n")
