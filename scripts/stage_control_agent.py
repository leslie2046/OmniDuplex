"""Private authenticated asynchronous Stage restart service.

The durable journal is also the idempotency registry. Interrupted operations
are marked unknown on startup and are never automatically replayed.
"""
import argparse
import errno
from datetime import datetime, timezone
import fcntl
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import subprocess
import threading
from contextlib import contextmanager

import stage_control as control
from stage_release import Release

ROOT = Path("/state")
MAINTENANCE_LOCK = Path("/run/stage-maintenance.lock")


@contextmanager
def maintenance_lock(path, *, shared=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise control.Rejected("maintenance_lock_unavailable") from None
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise control.Rejected("maintenance_lock_unavailable")
        try:
            fcntl.flock(stream, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise control.Rejected("maintenance_in_progress") from None
        except OSError:
            raise control.Rejected("maintenance_lock_unavailable") from None
        yield


def guarded_restart(*args):
    with maintenance_lock(MAINTENANCE_LOCK):
        return control.restart(*args)
TERMINAL = ("rejected", "unknown", "restart_returned", "service_routable")
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{32,128}")
OP_RE = re.compile(r"[0-9a-f]{32}")


def token(root):
    path = root / "token"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as stream:
            stream.write(secrets.token_urlsafe(48) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise ValueError("Unsafe token file")
    value = path.read_text().strip()
    if not TOKEN_RE.fullmatch(value):
        raise ValueError("Invalid token file")
    return value


def stamp():
    return datetime.now(timezone.utc).isoformat()


class Journal:
    def __init__(self, root, project, profile, execute=control.restart, release=None, *, parallel=False):
        self.path = root / "operations.sqlite3"
        self.project, self.profile, self.execute = project, profile, execute
        self.release=release
        self.parallel=parallel
        self.mutex = threading.Lock()
        self.batch_uncertain = False
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS operations (
                id TEXT PRIMARY KEY, request TEXT NOT NULL,
                state TEXT NOT NULL, created TEXT NOT NULL,
                updated TEXT NOT NULL, code TEXT)""")
            db.execute("UPDATE operations SET state='unknown',code='agent_interrupted',updated=? WHERE state='running'", (stamp(),))

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def get(self, op):
        with self.connect() as db:
            row = db.execute("SELECT * FROM operations WHERE id=?", (op,)).fetchone()
        if row is None:
            return None
        body = json.loads(row["request"])
        return {"id": op, "service": body["service"], "replica": body["replica"],
                "state": row["state"], "created_at": row["created"], "updated_at": row["updated"],
                "code": row["code"], "readiness_verified": row["state"] == "service_routable"}

    def submit(self, body):
        validate(body, self.profile, release_enabled=self.release is not None)
        if body["service"] in ("llm-api","tts-api") and not self.parallel:
            raise control.Rejected("unsupported_stage")
        op = body["id"]
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":"))
        with self.mutex:
            with self.connect() as db:
                old = db.execute("SELECT request FROM operations WHERE id=?", (op,)).fetchone()
                if old:
                    if old["request"] != encoded:
                        raise control.Rejected("idempotency_conflict")
                    return self.get(op)
                running = [json.loads(row["request"]) for row in db.execute("SELECT request FROM operations WHERE state='running'")]
                blocked = bool(running and (self.batch_uncertain or not self.parallel)) or any(
                    body["service"] == "release" or entry["service"] in ("release", body["service"]) for entry in running)
                # Keep idempotency records permanently, fail closed at capacity.
                if db.execute("SELECT count(*) FROM operations").fetchone()[0] >= 10000:
                    raise control.Rejected("journal_full")
                now = stamp()
                # A validated competing intent is explicitly and durably rejected
                # before Docker, even if the HTTP response is lost. Do not
                # turn an authenticated, definite refusal into a false unknown.
                db.execute("INSERT INTO operations VALUES (?,?,?,?,?,?)",
                           (op, encoded, "rejected" if blocked else "running", now, now,
                            "operation_in_progress" if blocked else None))
            if not blocked:
                threading.Thread(target=self.work, args=(body,), daemon=True).start()
            return self.get(op)

    def work(self, body):
        state, code = "unknown", "execution_uncertain"
        try:
            result = (self.release.run(body) if body["service"]=="release" else
                self.execute(self.project, self.profile, body["service"], body["replica"], body["started_at"]))
            if result["state"] in ("service_routable", "unknown"):
                state, code = result["state"], result.get("code")
        except control.Rejected as exc:
            state, code = "rejected", str(exc)
        except Exception:
            # A timeout or failed Docker command may have changed the target.
            # Never retry a disruptive operation automatically.
            pass
        with self.mutex:
            with self.connect() as db:
                db.execute("UPDATE operations SET state=?,code=?,updated=? WHERE id=?", (state, code, stamp(), body["id"]))
                # Keep already-running peers independent; no new dispatch is
                # admitted in a cohort with an uncertain result. After the
                # cohort ends, Console's durable unresolved guard controls
                # audited recovery (old Agent unknown rows are never replayed).
                if db.execute("SELECT 1 FROM operations WHERE state='running'").fetchone():
                    self.batch_uncertain = self.batch_uncertain or state == "unknown"
                else:
                    self.batch_uncertain = False


def validate(body, profile, release_enabled=False):
    fields={"id", "service", "replica", "started_at", "confirm"}
    release=isinstance(body,dict) and body.get("service")=="release"
    if release:
        if not release_enabled or profile not in ("aura","cascade_judge_9b"):
            raise control.Rejected("release_disabled")
        fields.add("release_ref")
    if not isinstance(body, dict) or set(body) != fields:
        raise control.Rejected("invalid_request")
    if body["confirm"] is not True or any(not isinstance(body[k], str) for k in ("id","service","replica","started_at")):
        raise control.Rejected("confirmation_required")
    if not OP_RE.fullmatch(body["id"]) or not re.fullmatch(r"[0-9a-f]{12}", body["replica"]):
        raise control.Rejected("invalid_target")
    if release and (not isinstance(body["release_ref"],str) or not re.fullmatch(r"[0-9a-f]{64}",body["release_ref"])):
        raise control.Rejected("invalid_release")
    if (not release and body["service"] not in control.PROFILES[profile]) or not 1 <= len(body["started_at"]) <= 64:
        raise control.Rejected("unsupported_stage")
    try:
        value = datetime.fromisoformat(body["started_at"].replace("Z", "+00:00"))
        if value.tzinfo is None:
            raise ValueError()
    except ValueError:
        raise control.Rejected("invalid_generation") from None


def handler(journal, credential, capacity=None):
    expected = ("Bearer " + credential).encode()
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5)
            super().setup()

        def log_message(self, *_):
            pass

        def reply(self, status, data):
            raw = json.dumps(data, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def authorized(self):
            values = self.headers.get_all("Authorization") or []
            if len(values) != 1 or not secrets.compare_digest(values[0].encode("utf-8"), expected):
                self.reply(401, {"code":"unauthorized"})
                return False
            return True

        def do_GET(self):
            if not self.authorized():
                return
            if self.path == "/v1/control/health":
                self.reply(200, {"version":1,"profile":journal.profile,
                                 "parallel_restart":bool(journal.parallel and capacity is not None),
                                 "api_worker_restart":bool(journal.parallel and capacity is not None and
                                                           journal.profile=="cascade_judge_9b")})
                return
            if self.path == "/v1/control/capacity":
                try:
                    self.reply(200, capacity.inspect()) if capacity else self.reply(404, {"code":"capacity_disabled"})
                except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, control.Rejected):
                    self.reply(409, {"code":"capacity_unavailable"})
                return
            if self.path == "/v1/control/release":
                if journal.release is None:
                    self.reply(404, {"code":"release_disabled"})
                else:
                    try:
                        self.reply(200,journal.release.status())
                    except control.Rejected:
                        self.reply(409,{"code":"release_not_prepared"})
                return
            logs = re.fullmatch(r"/v1/control/logs/([a-z0-9-]{1,16})/([0-9a-f]{12})/(50|100|200)", self.path)
            if logs:
                try:
                    result=control.log_preview(journal.project,journal.profile,logs[1],logs[2],int(logs[3]))
                    self.reply(200,result)
                except (control.Rejected,OSError,subprocess.SubprocessError,ValueError,TypeError,KeyError):
                    self.reply(409,{"code":"logs_unavailable"})
                return
            match = re.fullmatch(r"/v1/control/operations/([0-9a-f]{32})", self.path)
            result = journal.get(match[1]) if match else None
            self.reply(200, result) if result else self.reply(404, {"code":"not_found"})

        def do_POST(self):
            if not self.authorized():
                return
            if self.path not in ("/v1/control/restart","/v1/control/upgrade","/v1/control/capacity"):
                self.reply(404, {"code":"not_found"})
                return
            try:
                lengths = self.headers.get_all("Content-Length") or []
                if len(lengths) != 1 or self.headers.get("Transfer-Encoding") or not re.fullmatch(r"[0-9]{1,4}", lengths[0]):
                    raise ValueError()
                length = int(lengths[0])
                if not 1 <= length <= 2048 or self.headers.get_content_type() != "application/json":
                    raise ValueError()
                body = json.loads(self.rfile.read(length))
                if self.path == "/v1/control/capacity":
                    if capacity is None:
                        self.reply(404,{"code":"capacity_disabled"}); return
                    try:
                        with journal.mutex, maintenance_lock(MAINTENANCE_LOCK):
                            with journal.connect() as db:
                                if db.execute("SELECT 1 FROM operations WHERE state='running'").fetchone():
                                    raise control.Rejected("operation_in_progress")
                            result = capacity.save(body)
                    except (OSError, subprocess.SubprocessError) as exc:
                        code = ("capacity_storage_unavailable" if isinstance(exc, OSError)
                                and exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS)
                                else "capacity_save_unconfirmed")
                        print("capacity_save_failed code=" + code, flush=True)
                        self.reply(503, {"code":code})
                        return
                    self.reply(200, result)
                    return
                if not isinstance(body,dict) or (body.get("service")=="release")!=(self.path=="/v1/control/upgrade"):
                    raise control.Rejected("invalid_operation")
                # Journal the validated, idempotent intent before any capacity
                # decision. CapacityStore.restart rechecks under the maintenance
                # lock; a refusal there is a durable, correlated rejected result
                # even if the POST response is lost. Never return an unjournaled
                # capacity 409 that Console cannot distinguish from uncertainty.
                self.reply(202, journal.submit(body))
            except control.Rejected as exc:
                self.reply(409, {"code":str(exc)})
            except (ValueError, UnicodeError, TimeoutError):
                self.reply(400, {"code":"invalid_request"})
    return Handler


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=("serve","token"), default="serve", nargs="?")
    args = p.parse_args()
    os.umask(0o077)
    credential = token(ROOT)
    if args.action == "token":
        print(credential)
        return
    project = os.environ.get("CONTROL_PROJECT", "omniduplex-stages")
    profile = os.environ.get("CONTROL_PROFILE", "aura")
    if profile not in control.PROFILES or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", project):
        raise ValueError("Invalid control profile/project")
    # One process per state volume. Startup recovery cannot invalidate
    # another running instance's journal.
    with (ROOT / "agent.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        release_dir=os.environ.get("CONTROL_RELEASE_DIR","")
        release=Release(release_dir,project,profile) if release_dir else None
        journal = Journal(ROOT, project, profile, execute=guarded_restart, release=release)
        with HTTPServer(("0.0.0.0", 8188), handler(journal, credential)) as server:
            server.serve_forever()


if __name__ == "__main__":
    main()
