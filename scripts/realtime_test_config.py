"""Literal, project-local configuration for the two Realtime test runners.

No shell evaluation, global environment mutation, or implicit network default.
Only the no-argument invocation reads .env.test; explicit CLI remains isolated.
"""
from __future__ import annotations

from contextlib import redirect_stderr
from dataclasses import dataclass, field
import io
import os
from pathlib import Path
import re
import stat
import uuid

ROOT = Path(__file__).resolve().parents[1]
MAX_FILE = 32 * 1024
KEYS = ("OD_REALTIME_TEST_API_KEY", "OD_PERF_LOCAL_KEY", "OD_PERF_API_KEY")
E2E_KEY = "OD_E2E_TEST_API_KEY"
INTERRUPT_KEY = "OD_ACCEPTANCE_INTERRUPT_API_KEY"
V04_FIXTURE_TOKEN = "OD_ACCEPTANCE_V04_FIXTURE_TOKEN"
FAULT_KEY = "OD_ACCEPTANCE_FAULT_API_KEY"
R01_FIXTURE_TOKEN = "OD_ACCEPTANCE_R01_FIXTURE_TOKEN"
# Recognize retired names solely to avoid silently changing an existing App.
LEGACY_KEYS = {
    "OD_ACCEPTANCE_VOICE_API_KEY": KEYS[1],
    "OD_ACCEPTANCE_BATCH_API_KEY": KEYS[1],
    "OD_ACCEPTANCE_STREAMING_API_KEY": KEYS[2],
    "OD_ACCEPTANCE_TOOL_API_KEY": KEYS[0],
}
# No-argument suites use the same App roles as the runner. Explicit selections
# are resolved against actual case IDs by acceptance_key_names below.
LOCAL_CASES = frozenset(("P04", "V01", "V02", "V03", "V05"))
API_CASES = frozenset(("V02", "V04", "J04"))
VOICE_CASES = LOCAL_CASES | API_CASES
SUITE_KEYS = {
    "smoke": (KEYS[0],), "concurrency": (KEYS[0],),
    "capacity": (KEYS[0],), "tools": (KEYS[0],), "cancel": (KEYS[0],),
    "history": (KEYS[0],), "recovery": (KEYS[0],), "interrupt": (KEYS[2],), "playback": (KEYS[1],),
    "protocol": KEYS[:2], "voice": KEYS[1:], "full": KEYS, "all": KEYS + (INTERRUPT_KEY, FAULT_KEY),
    "fault": (FAULT_KEY,),
    "judge": (KEYS[2],), "judge-text": (KEYS[2],), "judge-offline": (),
}


def acceptance_key_names(cases):
    names = []
    if set(cases) - VOICE_CASES - {"R01"}:
        names.append(KEYS[0])
    if LOCAL_CASES.intersection(cases):
        names.append(KEYS[1])
    if API_CASES.intersection(cases):
        names.append(KEYS[2])
    if "V04" in cases and "R01" in cases:
        # The aggregate has a separate controlled TTS App; the ordinary API
        # voice/performance App must continue to exercise its real routes.
        names.append(INTERRUPT_KEY)
    if "R01" in cases:
        names.append(FAULT_KEY)
    return tuple(names)


def check_legacy_keys(values, names):
    for old, canonical in LEGACY_KEYS.items():
        if canonical in names and values.get(old):
            require(values.get(old) == values.get(canonical),
                    "env_test_migrate_" + old + "_to_" + canonical)


COMMON = ("OD_TEST_ENDPOINT", "OD_TEST_RUN", "OD_TEST_CONFIRM_TARGET",
          "OD_TEST_MODE", "OD_TEST_REPORT_DIR", *KEYS, E2E_KEY, INTERRUPT_KEY, V04_FIXTURE_TOKEN, FAULT_KEY, R01_FIXTURE_TOKEN, *LEGACY_KEYS)
ACCEPTANCE = {
    "OD_ACCEPTANCE_SUITE": "--suite",
    "OD_ACCEPTANCE_PARALLEL": "--parallel",
    "OD_ACCEPTANCE_EXPECT_CAPACITY": "--expect-capacity",
    "OD_ACCEPTANCE_V04_FIXTURE_CONFIRMED": "--v04-fixture-confirmed",
    "OD_ACCEPTANCE_V04_FIXTURE_PORT": "--v04-fixture-port",
    "OD_ACCEPTANCE_R01_FIXTURE_CONFIRMED": "--r01-fixture-confirmed",
    "OD_ACCEPTANCE_R01_FIXTURE_PORT": "--r01-fixture-port",
    "OD_ACCEPTANCE_R01_FIXTURE_HOST": "--r01-fixture-host",
    "OD_ACCEPTANCE_TIMEOUT": "--timeout",
    "OD_ACCEPTANCE_GLOBAL_TIMEOUT": "--global-timeout",
    "OD_ACCEPTANCE_RELEASE_WAIT": "--release-wait",
    "OD_ACCEPTANCE_MAX_TURNS": "--max-turns",
    "OD_ACCEPTANCE_MAX_CONNECTIONS": "--max-connections",
    "OD_ACCEPTANCE_VOICE_WAV": "--voice-wav",
    "OD_ACCEPTANCE_VOICE_EXPECTED_ASR": "--voice-expected-asr",
    "OD_ACCEPTANCE_INTERRUPT_POSITIVE_WAV": "--interrupt-positive-wav",
    "OD_ACCEPTANCE_INTERRUPT_POSITIVE_EXPECTED_ASR": "--interrupt-positive-expected-asr",
    "OD_ACCEPTANCE_INTERRUPT_NEGATIVE_WAV": "--interrupt-negative-wav",
    "OD_ACCEPTANCE_INTERRUPT_NEGATIVE_EXPECTED_ASR": "--interrupt-negative-expected-asr",
}
PERFORMANCE = {
    "OD_PERF_PROFILE": "--profile",
    "OD_PERF_CONCURRENCY": "--concurrency",
    "OD_PERF_REPEATS": "--repeats",
    "OD_PERF_WARMUP": "--warmup",
    "OD_PERF_TAIL_MS": "--tail-ms",
    "OD_PERF_MAX_TURNS": "--max-turns",
    "OD_PERF_MAX_RUN_SECONDS": "--max-run-seconds",
    "OD_PERF_MAX_OUTPUT_TOKENS": "--max-output-tokens",
    "OD_PERF_MAX_OUTPUT_SECONDS": "--max-output-seconds",
    "OD_PERF_TIMEOUT": "--timeout",
    "OD_PERF_TRACE_GRACE": "--trace-grace",
}
ALLOWED = set(COMMON) | set(ACCEPTANCE) | set(PERFORMANCE) | {
    "OD_PERF_WAV", "OD_PERF_SPEECH_END_SAMPLE", "OD_PERF_TTS_READY_WAIT_MS",
}
NAME = re.compile(r"[A-Z_][A-Z0-9_]*\Z")


class TestConfigError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def require(condition, code):
    if not condition:
        raise TestConfigError(code)


@dataclass(frozen=True)
class TestConfig:
    argv: tuple[str, ...] = field(repr=False)
    keys: dict[str, str] = field(repr=False)
    report_base: Path = field(repr=False)


def read_literal_file(path: Path):
    """Read regular bounded UTF-8 file; quotes strip only, never expand."""
    require(not path.is_symlink(), "env_test_symlink_not_allowed")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return {}
    except OSError:
        raise TestConfigError("env_test_unreadable") from None
    try:
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_size <= MAX_FILE, "env_test_invalid_file")
            raw = stream.read(MAX_FILE + 1)
        require(len(raw) <= MAX_FILE, "env_test_too_large")
        body = raw.decode("utf-8-sig")
    except (OSError, UnicodeError):
        raise TestConfigError("env_test_unreadable") from None
    values = {}
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        name, value = name.strip(), value.strip()
        require(sep and NAME.fullmatch(name), "env_test_invalid_assignment")
        require(name in ALLOWED, "env_test_unknown_option")
        require(name not in values, "env_test_duplicate_option")
        if value.startswith(("'", '"')):
            require(len(value) >= 2 and value.endswith(value[0]) and value[0] not in value[1:-1],
                    "env_test_invalid_quote")
            value = value[1:-1]
        else:
            require(not any(c in value for c in ("'", '"')), "env_test_invalid_quote")
        require(len(value) <= 4096 and not any(ord(c) < 32 for c in value), "env_test_invalid_value")
        values[name] = value
    # Restrict persisted credentials on POSIX. Windows ACLs aren't expressed
    # reliably by the POSIX mode bits, so document protecting that file there.
    if os.name == "posix" and any(values.get(key) for key in (*KEYS, E2E_KEY, INTERRUPT_KEY, V04_FIXTURE_TOKEN, FAULT_KEY, R01_FIXTURE_TOKEN, *LEGACY_KEYS)):
        require(not (info.st_mode & 0o077), "env_test_permissions_use_chmod_600")
    return values


def binary(values, name, default="0"):
    value = values.get(name, default)
    require(value in ("0", "1"), "env_test_invalid_boolean")
    return value == "1"


def load_config(kind, *, root=ROOT, environ=None):
    """Map allowlisted config into the existing CLI; process env wins."""
    require(kind in ("acceptance", "performance", "tts_performance", "asr_performance", "llm_performance"), "env_test_invalid_runner")
    root = Path(root)
    file_values = read_literal_file(root / ".env.test")
    source = os.environ if environ is None else environ
    process = {name: source[name] for name in ALLOWED if name in source}
    values = {**file_values, **process}
    for value in values.values():
        require(isinstance(value, str) and len(value) <= 4096
                and not any(ord(c) < 32 for c in value), "env_test_invalid_value")
    endpoint = values.get("OD_TEST_ENDPOINT")
    require(endpoint, "env_test_missing_OD_TEST_ENDPOINT")
    run = binary(values, "OD_TEST_RUN")
    confirm = binary(values, "OD_TEST_CONFIRM_TARGET")
    require(not run or confirm, "env_test_run_requires_confirmation")
    perf_keys = KEYS[1:]
    if kind in ("performance", "tts_performance"):
        profile = values.get("OD_PERF_PROFILE") or "both"
        require(profile in ("both", "local", "api"), "env_test_invalid_runner_option")
        perf_keys = KEYS[1:] if profile == "both" else (KEYS[1] if profile == "local" else KEYS[2],)
    if kind in ("asr_performance", "llm_performance"):
        perf_keys = (KEYS[2],)
    if kind == "acceptance":
        suite = values.get("OD_ACCEPTANCE_SUITE") or "smoke"
        require(suite in SUITE_KEYS, "env_test_invalid_runner_option")
        selected_keys = SUITE_KEYS[suite]
        check_legacy_keys(values, selected_keys)
    else:
        selected_keys = perf_keys
    mode = values.get("OD_TEST_MODE", "staging")
    require(mode in ("staging", "live"), "env_test_invalid_mode")
    # Changing target in process env must not send a stored file's Key to a
    # newly pointed-to URL using the old file's standing confirmation.
    if run and "OD_TEST_ENDPOINT" in process and endpoint != file_values.get("OD_TEST_ENDPOINT"):
        require(process.get("OD_TEST_RUN") == "1" and process.get("OD_TEST_CONFIRM_TARGET") == "1",
                "env_test_endpoint_override_requires_env_confirmation")
        require(all(not values.get(name) or process.get(name) for name in selected_keys),
                "env_test_endpoint_override_requires_env_key")
        if kind == "acceptance" and suite == "all" and values.get("OD_ACCEPTANCE_V04_FIXTURE_CONFIRMED") == "1":
            require(process.get("OD_ACCEPTANCE_V04_FIXTURE_CONFIRMED") == "1",
                    "env_test_endpoint_override_requires_fixture_confirmation")
        if kind == "acceptance" and suite in ("all","fault") and values.get("OD_ACCEPTANCE_R01_FIXTURE_CONFIRMED") == "1":
            require(process.get("OD_ACCEPTANCE_R01_FIXTURE_CONFIRMED") == "1",
                    "env_test_endpoint_override_requires_fixture_confirmation")
    # Only build option values (not secrets) as literal single argv elements.
    # --name=value cannot be interpreted as another option, even if malformed.
    report_base = root / values.get("OD_TEST_REPORT_DIR", "test-results")
    require(values.get("OD_TEST_REPORT_DIR", "test-results") != "", "env_test_empty_report_dir")
    args = ["--url=" + endpoint]
    if kind == "acceptance":
        args += ["--mode=" + mode, "--report-dir=" + str(report_base / "acceptance")]
        args += ["--confirm-test-target"] if run else ["--dry-run"]
        mapping = ACCEPTANCE
        keys = {name: values.get(name, "") for name in selected_keys}
        if suite in ("all","fault"):
            keys[R01_FIXTURE_TOKEN] = values.get(R01_FIXTURE_TOKEN,"")
            for reserved in (*KEYS, INTERRUPT_KEY):
                keys.setdefault(reserved, values.get(reserved,""))
        if suite in ("judge", "judge-text"):
            values.setdefault("OD_ACCEPTANCE_MAX_TURNS","auto")
            values.setdefault("OD_ACCEPTANCE_MAX_CONNECTIONS","auto")
            values.setdefault("OD_ACCEPTANCE_TIMEOUT","60")
            values.setdefault("OD_ACCEPTANCE_GLOBAL_TIMEOUT","300")
        if suite == "all":
            keys[V04_FIXTURE_TOKEN] = values.get(V04_FIXTURE_TOKEN,"")
            # Absent caps derive exactly the declared finite All plan; an
            # existing numeric budget is never silently increased.
            values.setdefault("OD_ACCEPTANCE_MAX_TURNS","auto")
            values.setdefault("OD_ACCEPTANCE_MAX_CONNECTIONS","auto")
            values.setdefault("OD_ACCEPTANCE_TIMEOUT","60")
            values.setdefault("OD_ACCEPTANCE_GLOBAL_TIMEOUT","300")
        # Explicit independent fixture wins; otherwise share the performance WAV.
        if not values.get("OD_ACCEPTANCE_VOICE_WAV"):
            values["OD_ACCEPTANCE_VOICE_WAV"] = values.get("OD_PERF_WAV", "")
    else:
        if kind in ("performance", "asr_performance"):
            wav = values.get("OD_PERF_WAV")
            speech_end = values.get("OD_PERF_SPEECH_END_SAMPLE")
            require(wav and speech_end, "env_test_missing_OD_PERF_WAV_or_SPEECH_END_SAMPLE")
            args += ["--wav=" + str(root / wav), "--speech-end-sample=" + speech_end]
        directory = {"performance": "performance", "tts_performance": "tts-performance",
                     "asr_performance": "asr-performance", "llm_performance": "llm-performance"}[kind]
        args += ["--report-dir=" + str(report_base / directory / ("run-" + uuid.uuid4().hex))]
        if run:
            args += ["--run", "--confirm-test-target"]
        mapping = PERFORMANCE if kind == "performance" else {
            **{k:v for k,v in PERFORMANCE.items() if k not in ("OD_PERF_TAIL_MS", "OD_PERF_MAX_OUTPUT_TOKENS")},
            "OD_PERF_TTS_READY_WAIT_MS": "--ready-wait-ms",
        }
        if kind == "asr_performance":
            mapping = {k:v for k,v in PERFORMANCE.items() if k != "OD_PERF_PROFILE"}
        if kind == "llm_performance":
            mapping = {k:v for k,v in PERFORMANCE.items() if k not in ("OD_PERF_PROFILE", "OD_PERF_TAIL_MS", "OD_PERF_MAX_OUTPUT_SECONDS")}
        keys = {name: values.get(name, "") for name in perf_keys}
    for name, option in mapping.items():
        if name in values and values[name] != "":
            val = str(root / values[name]) if name in {
                "OD_ACCEPTANCE_VOICE_WAV", "OD_ACCEPTANCE_INTERRUPT_POSITIVE_WAV",
                "OD_ACCEPTANCE_INTERRUPT_NEGATIVE_WAV",
            } else values[name]
            args.append(option + "=" + val)
    return TestConfig(tuple(args), keys, report_base)


def safe_parse(parser, argv):
    """Do not allow argparse to echo a malformed dotenv value."""
    with redirect_stderr(io.StringIO()):
        try:
            return parser(list(argv))
        except SystemExit:
            raise TestConfigError("env_test_invalid_runner_option") from None
