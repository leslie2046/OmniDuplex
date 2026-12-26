"""Bounded operational signals for Native GPU Stage processes and membership."""
from contextlib import contextmanager
import os
import logging
import re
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


# Use actual upstream error templates without interpolation (args may contain
# model input, request IDs or tensors). Include exception class and selected
# operational diagnostic messages, but never traceback, arbitrary repr or
# request body. Attach only to upstream logger namespaces, not Python root.
_OPERATIONAL = re.compile(
    r"(?i)(?:cuda out of memory|cuda error|nccl error|failed to allocate|"
    r"insufficient memory|no available memory|connection refused|connection reset|"
    r"timed out|timeout|broken pipe|handshake|engine core|enginecore|registration|"
    r"failed to start|fatal error|input stream validation|scheduler|driver error|"
    r"error|failed|not found|invalid|unexpected|cannot|unable|unsupported|exceeded|unavailable|rejected|aborted|disconnected)"
)


_EXCEPTION_DETAIL = re.compile(
    r"(?i)(?:cuda out of memory|cuda error|nccl error|failed to allocate|insufficient memory|"
    r"no available memory|connection refused|connection reset|timed out|timeout|broken pipe|"
    r"handshake|engine core|enginecore|registration|failed to start|fatal error|scheduler|driver error)"
)
_CONTENT_HINT = re.compile(r"(?i)(?:system prompt|system message|conversation history|"
                           r"transcript|tool arguments|reasoning content|request body|audio data|traceback|stack trace)")


def exception_details(exc):
    if not isinstance(exc, BaseException):
        return None, None
    error_type = type(exc).__name__
    first = exc.args[0] if exc.args else None
    if type(first) is str:
        # Never publish a multiline traceback carried in an exception string.
        first = first.split("\n", 1)[0].split("\r", 1)[0][:512]
        if _EXCEPTION_DETAIL.search(first) and not _CONTENT_HINT.search(first):
            return error_type, first
    return error_type, None


class OperationalErrors(logging.Handler):
    def __init__(self, component):
        super().__init__(logging.ERROR)
        self.component = component
        self.pid = os.getpid()

    def emit(self, record):
        try:
            if self.pid != os.getpid() or record.levelno < logging.ERROR:
                return
            msg = record.msg[:512].split("\n", 1)[0].split("\r", 1)[0] if type(record.msg) is str else None
            # Never format logging args or tracebacks. Require an operational
            # diagnostic marker for free-form templates; other errors still
            # expose their class and a fixed reason.
            if not msg or not _OPERATIONAL.search(msg[:512]) or _CONTENT_HINT.search(msg[:512]):
                msg = "Upstream engine reported an error"
            error_type, detail = exception_details(record.exc_info[1] if record.exc_info else None)
            if detail:
                msg = msg[:256] + " | " + detail[:256]
            otel_logs.emit_detail(
                self.component, "stage.error" if self.component in otel_logs.STAGE_COMPONENTS else "runtime.error",
                error_type=error_type, error_code="upstream_error", phase="runtime",
                source=record.name.partition(".")[0], source_line=record.lineno,
                message=msg)
        except Exception:
            pass


class OperationalScope:
    def __init__(self, component, *, configure=False):
        self.component = component
        self.owns_sink = configure
        self.handler = None
        self.loggers = []
        if not component or (configure and not otel_logs.configure(component)):
            return
        try:
            self.handler = OperationalErrors(component)
            for name in ("vllm", "vllm_omni"):
                log = logging.getLogger(name)
                for old in list(log.handlers):
                    if isinstance(old, OperationalErrors) and old.pid != os.getpid():
                        log.removeHandler(old)
                log.addHandler(self.handler)
                self.loggers.append(log)
        except Exception:
            self.finish()

    def finish(self):
        for log in self.loggers:
            if self.handler:
                log.removeHandler(self.handler)
        self.loggers.clear()
        if self.handler:
            self.handler.close()
            self.handler = None
        if self.owns_sink and self.component:
            otel_logs.shutdown(self.component, stopping=False)
            self.owns_sink = False


def begin_core(stage_id):
    # Values are internal launch identity, not credentials or user configuration.
    stage = os.environ.get("_OD_OTEL_LOG_STAGE")
    pipeline = os.environ.get("_OD_OTEL_LOG_PIPELINE")
    if stage not in otel_logs.STAGE_ROLES:
        roles = otel_logs.NATIVE_STAGES.get(pipeline, ())
        stage = roles[stage_id] if type(stage_id) is int and 0 <= stage_id < len(roles) else None
    return OperationalScope("stage_" + stage if stage else None, configure=True)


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
            otel_logs.emit_detail(component, "stage.error", phase="process",
                                  error_type="SystemExit", error_code="stage_nonzero_exit",
                                  message=("Stage process exited with code %d" % error.code
                                           if type(error.code) is int else "Stage process exited abnormally"))
        raise
    except Exception as exc:
        otel_logs.emit(component, "stage.failed", error_code="stage_uncaught_error")
        error_type, message = exception_details(exc)
        otel_logs.emit_detail(component, "stage.error", phase="process",
                              error_type=error_type, error_code="stage_uncaught_error",
                              message=message or "Stage process raised an uncaught exception")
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

