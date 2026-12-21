"""Bounded operational signals for Native GPU Stage processes and membership."""
from contextlib import contextmanager
import os
from pathlib import Path
import stat

from omniduplex_native import otel_logs

_HEAD_COMPONENT = {"omniduplex_cascade_judged": "cascade", "aura_omni": "aura"}
_MARKER_DIR = Path("/run/omniduplex-otel")  # Container-local, not /tmp or the shared socket volume.


def stage_for(pipeline, args):
    component = _HEAD_COMPONENT.get(pipeline) if type(pipeline) is str else None
    if component is None or "--headless" not in args or args.count("--stage-id") != 1:
        return None
    pos = args.index("--stage-id") + 1
    if pos >= len(args) or args[pos] not in ("0", "1", "2", "3", "4"):
        return None
    number = int(args[pos])
    roles = otel_logs.NATIVE_STAGES[component]
    return roles[number] if number < len(roles) else None


def relaunched(stage):
    """Proof of a prior process start in this same container, not a recreate."""
    if stage not in otel_logs.STAGE_ROLES:
        return False
    try:
        _MARKER_DIR.mkdir(mode=0o700, exist_ok=True)
        directory = _MARKER_DIR.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid()
                or directory.st_mode & 0o077):
            return False
        path = _MARKER_DIR / stage
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            info = path.lstat()
            return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                    and not info.st_mode & 0o077)
        os.close(fd)
    except OSError:
        pass
    return False


@contextmanager
def stage_process_logs(pipeline, args):
    stage = stage_for(pipeline, args)
    component = "stage_" + stage if stage else None
    if component is None or not otel_logs.configure(component):
        yield
        return
    otel_logs.emit(component, "stage.starting")
    if relaunched(stage):
        otel_logs.emit(component, "stage.restarted")
    try:
        yield
    except SystemExit as error:
        if error.code is not None and error.code != 0:
            otel_logs.emit(component, "stage.failed", error_code="stage_nonzero_exit")
        raise
    except Exception:
        otel_logs.emit(component, "stage.failed", error_code="stage_uncaught_error")
        raise
    finally:
        # Only observed Python control flow reaches this path; SIGKILL does not.
        otel_logs.emit(component, "stage.exited")
        otel_logs.shutdown(component, stopping=False)


def report_routable(result, seen):
    """Report stage-level Head observations, never infer the state of a replica."""
    component = otel_logs.active_head()
    if component is None:
        return
    if result["warmup_pending"]:
        seen.clear()
        return
    roles = otel_logs.NATIVE_STAGES[component]
    now = {row["stage_id"] for row in result["stages"]
           if row["mode"] == "coordinator" and row["routable"] > 0
           and 0 <= row["stage_id"] < len(roles)}
    for index in sorted(now - seen):
        otel_logs.emit(component, "stage.routable", stage=roles[index])
    seen.clear()
    seen.update(now)
