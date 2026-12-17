"""Load optional build-only dotenv values without executing shell code."""
import os
from pathlib import Path
import re
import sys

KEYS = {"PUSH", "BUILD_REGISTRY", "IMAGE_REPOSITORY", "IMAGE_TAG",
        "OMNI_BASE_IMAGE", "OMNI_SOURCE_COMMIT", "OMNI_WHEEL",
        "CONSOLE_REGISTRY", "CONSOLE_TAG", "NODE_AGENT_TAG"}


def build_settings():
    path = Path(__file__).resolve().parents[1] / ".env.build"
    env = dict(os.environ)
    if path.exists():
        values = {}
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or key not in KEYS or key in values or not re.fullmatch(r"[A-Za-z0-9_./:@+-]*", value):
                raise SystemExit("Invalid .env.build entry: " + key)
            values[key] = value
        for key, value in values.items():
            env.setdefault(key, value)
    return env


def main():
    env = build_settings()
    env["_OD_BUILD_ENV_LOADED"] = "1"
    os.execvpe("sh", ["sh", *sys.argv[1:]], env)


if __name__ == "__main__":
    main()
