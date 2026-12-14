"""Local operator-only PostgreSQL backup and restore using Compose DB tools."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import tempfile


def directory(path):
    path.mkdir(mode=0o700, exist_ok=True, parents=True)
    info=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077:
        raise ValueError("Backup directory must be owned by the operator with mode 0700")
    return path


@contextmanager
def lock(path):
    fd=os.open(path/".lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"r+") as stream:
        fcntl.flock(stream,fcntl.LOCK_EX)
        yield


@contextmanager
def archive(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size<5:
            raise ValueError("Expected a nonempty regular PostgreSQL archive")
        if stream.read(5)!=b"PGDMP":
            raise ValueError("Expected a pg_dump custom-format archive")
        stream.seek(0)
        yield stream


def db(compose,*args,**kwargs):
    return compose("exec","-T","db",*args,**kwargs)


def dump(compose,folder,prefix="console"):
    stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path=folder/(prefix+"-"+stamp+"-"+secrets.token_hex(4)+".dump")
    fd,temp=tempfile.mkstemp(prefix=".partial-",dir=folder)
    try:
        with os.fdopen(fd,"wb") as out:
            db(compose,"pg_dump","-U","console","-d","omniduplex","-Fc","--no-owner","--no-privileges",stdout=out)
            out.flush()
            os.fsync(out.fileno())
        with archive(temp) as source:
            check(compose,source)
        os.link(temp,path)
        return path
    finally:
        Path(temp).unlink(missing_ok=True)


def check(compose,source):
    source.seek(0)
    db(compose,"pg_restore","--list",stdin=source,stdout=subprocess.DEVNULL)
    # Decode every archive data segment without executing SQL.
    source.seek(0)
    db(compose,"pg_restore","--file=/dev/null",stdin=source,stdout=subprocess.DEVNULL)
    source.seek(0)


def running_services(compose):
    result=compose("ps","--status","running","--services",capture_output=True,text=True)
    return set(result.stdout.splitlines()) & {"api","web"}


def restore(compose,folder,source):
    check(compose,source)
    running=running_services(compose)
    print("Stopping Console API and web; Native model containers are unaffected.",flush=True)
    compose("stop","web","api")
    try:
        safety=dump(compose,folder,"pre-restore")
        print("Pre-restore safety archive:",safety,flush=True)
        # A schema replacement in the SAME transaction as restore avoids
        # stale objects left by newer schema versions. No dropdb/createdb.
        # Generate the archive SQL in the DB container, then execute it in
        # one psql transaction with ON_ERROR_STOP.
        source.seek(0)
        db(compose,"sh","-eu","-c",RESTORE_SCRIPT,stdin=source)
    except BaseException:
        print("Restore failed or was interrupted. Console remains stopped; inspect the DB and safety archive before restarting.",file=sys.stderr)
        raise
    print("Database restored. Console remains stopped. Run the normal deployment command with a compatible image/tag to migrate and resume.",flush=True)


RESTORE_SCRIPT = """
umask 077
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM
cat > "$work/archive"
{
  printf '%s\\n' 'DROP SCHEMA public CASCADE;' 'CREATE SCHEMA public AUTHORIZATION console;'
  pg_restore --no-owner --no-privileges --file=- "$work/archive"
} > "$work/restore.sql"
psql -X -U console -d omniduplex --single-transaction --set ON_ERROR_STOP=1 --file "$work/restore.sql" > /dev/null
"""


def operate(action,compose,folder,file=None,confirm=False):
    folder=directory(folder)
    with lock(folder):
        if action=="backup-list":
            for path in sorted(folder.glob("*.dump"),reverse=True):
                if path.is_file() and not path.is_symlink():
                    print(f"{path.name}\\t{path.stat().st_size} bytes")
            return
        if action=="backup":
            print("Backup created:",dump(compose,folder))
            return
        if action=="restore" and not confirm:
            raise ValueError("Restore replaces the database. Pass --confirm after checking the archive.")
        with archive(file) as source:
            if action=="backup-check":
                check(compose,source)
                print("Archive format and full decode check passed; not a trial restore.")
            elif action=="restore":
                restore(compose,folder,source)
            else:
                raise ValueError("Unknown backup operation")
