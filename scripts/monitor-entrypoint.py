"""Initialize a persistent private token and run the existing sampler."""
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
from datetime import datetime, timezone
import urllib.request

TOKEN = Path("/run/monitor-token/token")


def token():
    try:
        fd = os.open(TOKEN, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as stream:
            stream.write(secrets.token_urlsafe(48) + "\n")
    info = TOKEN.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise ValueError("Unsafe monitor token file")
    value = TOKEN.read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", value):
        raise ValueError("Invalid monitor token")
    return value


def health():
    req = urllib.request.Request("http://127.0.0.1:8187/v1/monitor/snapshot",
                                 headers={"Authorization": "Bearer " + token()})
    with urllib.request.urlopen(req, timeout=3) as response:
        data = json.loads(response.read(65537))
    stamp = datetime.fromisoformat(data["sampled_at"])
    age = (datetime.now(timezone.utc) - stamp).total_seconds()
    if not -10 <= age <= 120:
        raise ValueError("Stale monitor snapshot")


def main():
    if sys.argv[1:] == ["health"]:
        health()
        return
    if sys.argv[1:] == ["token"]:
        print(token())
        return
    token()
    args = [sys.executable, "/srv/monitor/inference-monitor.py",
            "--profile", os.environ.get("MONITOR_PROFILE", "aura"),
            "--project", os.environ.get("MONITOR_PROJECT", "omniduplex-stages"),
            "--interval", os.environ.get("MONITOR_INTERVAL", "15"),
            "--bind", "0.0.0.0", "--port", "8187", "--token-file", str(TOKEN)]
    for env, flag in (("MONITOR_NATIVE_READINESS", "--native-readiness"),
                      ("MONITOR_STAGE_MEMORY", "--stage-memory")):
        value = os.environ.get(env, "1")
        if value not in ("0", "1"):
            raise ValueError("Expected 0 or 1 for " + env)
        if value == "1":
            args.append(flag)
    os.execv(sys.executable, args)


if __name__ == "__main__":
    main()
