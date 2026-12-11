"""Best-effort same-host codec timestamps; no payload or scheduling changes."""
import hashlib
import os
from pathlib import Path
import tempfile
import time

ROOT = Path("/tmp/omniduplex-codec-timing")
TTL = 3600
_last_gc = 0.0


def _path(rid, kind):
    if not isinstance(rid, str) or not rid.startswith("duplex-s."):
        return None
    return ROOT / (hashlib.sha256(rid.encode()).hexdigest() + "." + kind)


def record(rid, kind):
    global _last_gc
    now = time.perf_counter()
    try:
        path = _path(rid, kind)
        if path is None:
            return
        ROOT.mkdir(mode=0o700, exist_ok=True)
        if now - _last_gc > 60:
            _last_gc = now
            wall = time.time()
            for entry in ROOT.iterdir():
                try:
                    if wall - entry.stat().st_mtime > TTL:
                        entry.unlink()
                except OSError:
                    pass
        if kind == "recv" and path.exists():
            return
        first = now
        if path.exists():
            first = float(path.read_text().split()[0])
        fd, name = tempfile.mkstemp(dir=ROOT)
        try:
            with os.fdopen(fd, "w") as f:
                f.write(f"{first} {now}")
            os.replace(name, path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
    except Exception:
        # Diagnostics must never fail inference.
        pass


def read(rid, kind):
    try:
        path = _path(rid, kind)
        if path is not None:
            first, last = map(float, path.read_text().split())
            return first, last
    except (OSError, ValueError):
        pass
    return None
