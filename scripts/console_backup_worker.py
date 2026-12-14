"""Periodic PostgreSQL backups. No Docker socket and no restore capability."""
import argparse
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

from console_backup import directory, lock, dump

NAME = re.compile(r"scheduled-(\d{8}T\d{6}Z)-[a-f0-9]{8}\.dump")
FOLDER = Path("/backups")
MARKER = ".last-success"


def setting(name,default,low,high):
    value=int(os.environ.get(name,str(default)))
    if not low<=value<=high:
        raise ValueError("Invalid "+name)
    return value


def archives(folder):
    results=[]
    for path in folder.iterdir():
        match=NAME.fullmatch(path.name)
        if not match:
            continue
        info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077:
            continue
        try:
            created=datetime.strptime(match[1],"%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        results.append((created,path))
    return sorted(results,reverse=True)


def prune(folder,stamp,days,minimum):
    candidates=archives(folder)
    for created,path in candidates[minimum:]:
        if created<stamp-timedelta(days=days):
            path.unlink()


def direct(*args,**kwargs):
    if args[:3]!=("exec","-T","db") or args[3] not in ("pg_dump","pg_restore"):
        raise ValueError("Unsupported worker database command")
    return subprocess.run(args[3:],check=True,timeout=3600,**kwargs)


def latest(folder):
    candidates=archives(folder)
    return candidates[0][0] if candidates else None


def run_once(folder,days,minimum):
    path=dump(direct,folder,"scheduled")
    prune(folder,datetime.now(timezone.utc),days,minimum)
    print("Scheduled backup verified:",path.name,flush=True)
    return path


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",nargs="?",default="loop",choices=("loop","once","health"))
    action=p.parse_args().action
    hours=setting("BACKUP_INTERVAL_HOURS",24,1,168)
    days=setting("BACKUP_RETENTION_DAYS",7,1,365)
    minimum=setting("BACKUP_MIN_KEEP",3,1,100)
    folder=directory(FOLDER)
    if action=="health":
        stamp=latest(folder)
        if stamp is None or not -300<=(datetime.now(timezone.utc)-stamp).total_seconds()<=hours*3600+7200:
            raise SystemExit("No recent successful scheduled backup")
        return
    while True:
        try:
            with lock(folder):
                stamp=datetime.now(timezone.utc)
                last=latest(folder)
                if action=="once" or last is None or last<=stamp-timedelta(hours=hours):
                    run_once(folder,days,minimum)
            if action=="once":
                return
        except (OSError,ValueError,subprocess.SubprocessError):
            print("Scheduled backup failed; verified archives retained",flush=True)
            if action=="once":
                raise SystemExit(1)
            time.sleep(300)
            continue
        time.sleep(60)


if __name__=="__main__":
    main()
