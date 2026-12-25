"""Provision only the dedicated capacity-state mount for the UID-0 Node Agent.

Run as a disposable, networkless, socket-free container with CHOWN only.
Do not recurse into arbitrary paths or touch the contents of any record.
"""
import os
from pathlib import Path
import re
import stat

RECORD = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\.json")


def prepare(root:Path,uid:int=0,gid:int=0):
    info=root.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("capacity_state_not_directory")
    # A host UID-created 0755 directory is not writable by capability-dropped
    # UID 0. Give only this mount's inode ownership to the actual Agent UID.
    os.chown(root,uid,gid,follow_symlinks=False)
    # Host lifecycle scripts must be able to test record existence, while
    # actual record files remain private to the runtime UID.
    os.chmod(root,0o755)
    with os.scandir(root) as entries:
        names=[e.name for e in entries if RECORD.fullmatch(e.name)]
    fd=os.open(root,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
    try:
        for name in names:
            before=os.stat(name,dir_fd=fd,follow_symlinks=False)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1:
                # Do not chown symlinks, hardlinks, unrelated data, or subdirectories.
                print("Capacity state contains an unsafe record; skipped.",flush=True)
                continue
            os.chown(name,uid,gid,dir_fd=fd,follow_symlinks=False)
            record=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
            try:
                after=os.fstat(record)
                if (before.st_dev,before.st_ino)!=(after.st_dev,after.st_ino) or after.st_nlink!=1:
                    raise ValueError("capacity_record_changed")
                os.fchmod(record,0o600)
            finally:
                os.close(record)
    finally:
        os.close(fd)


if __name__=="__main__":
    try:
        if os.geteuid()!=0 or os.getegid()!=0:
            raise ValueError("capacity_prepare_requires_agent_uid")
        prepare(Path("/capacity-state"))
    except (OSError,ValueError):
        raise SystemExit("Capacity state ownership could not be prepared. Check the dedicated bind mount and UID mapping.") from None
