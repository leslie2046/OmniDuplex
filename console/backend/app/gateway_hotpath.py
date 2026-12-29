"""Opt-in, loop-wide, bounded Gateway timing, never payloads or identities.

One record per active (up to 10s) observation window, not per session.
Timing aggregates are not disjoint spans or a complete CPU profile.
"""
import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic_ns, process_time_ns, thread_time_ns, time_ns
from uuid import uuid4

INTERVAL = .05
WINDOW_NS = 10_000_000_000
MAX_SESSIONS = 32
# Keep the enclosing hot-path operations; the individual JSON/Base64/
# projection substeps measured in v1 were consistently sub-millisecond.
SYNC = frozenset(("upload_native_validate_encode", "download_public_projection",
                  "trace_observe", "stage_io_observe"))
PERSIST = frozenset(("trace_persist", "stage_io_persist", "tool_io_persist"))
WAIT = frozenset(("upstream_send", "mcp_send", "client_send")) | PERSIST
RESOLVER = ("resolver_server_input_ms", "resolver_queue_ms",
            "resolver_lookup_ms", "resolver_server_return_ms")
COUNTS = frozenset(("upload_audio", "upload_control", "download_audio", "download_control",
                    "trace_persist_batches", "trace_persist_rows", "stage_io_persist_batches",
                    "stage_io_persist_rows", "tool_io_persist_batches", "tool_io_persist_rows"))
_loops = {}
_logger = logging.getLogger("uvicorn.error")


def ms(ns):
    return round(ns / 1_000_000, 3)


def _cpu_stat(root=Path("/sys/fs/cgroup")):
    """Small, fixed Linux cgroup v2 CPU files; unavailable fields stay absent.

    Read only at window boundaries; no scans of processes or arbitrary paths.
    Counters may reset if the cgroup changes, so never report negative deltas.
    """
    result = {}
    try:
        quota, period = (root / "cpu.max").read_text().split()
        period = int(period)
        if period > 0:
            result["quota_cores"] = None if quota == "max" else round(int(quota) / period, 3)
    except (OSError, ValueError):
        pass
    try:
        for line in (root / "cpu.stat").read_text().splitlines():
            key, _, value = line.partition(" ")
            if key in ("usage_usec", "nr_periods", "nr_throttled", "throttled_usec"):
                result[key] = int(value)
    except (OSError, ValueError):
        pass
    return result


class _Window:
    def __init__(self):
        self.started = monotonic_ns()
        self.utc_start = time_ns() // 1_000_000
        self.cpu_start = (process_time_ns(), thread_time_ns())
        self.cgroup_start = _cpu_stat()
        self.counts = {}
        self.sync = {}
        self.waits = {}
        self.lag = {}
        self.resolver = {}
        self.authorization = {}
        self.joined = self.finished = self.active_peak = 0

    def record(self, rec, wall, cpu=None, now=None):
        rec["count"] = rec.get("count", 0) + 1
        rec["wall_total_ns"] = rec.get("wall_total_ns", 0) + wall
        peak = wall >= rec.get("wall_max_ns", -1)
        if peak:
            rec["wall_max_ns"] = wall
            rec["max_at_offset_ns"] = (now if now is not None else monotonic_ns()) - self.started
            if cpu is not None:
                rec["cpu_at_wall_max_ns"] = cpu
        if wall >= 20_000_000:
            rec["ge_20ms"] = rec.get("ge_20ms", 0) + 1
        if wall >= 100_000_000:
            rec["ge_100ms"] = rec.get("ge_100ms", 0) + 1
        if cpu is not None:
            rec["cpu_total_ns"] = rec.get("cpu_total_ns", 0) + cpu
        return peak

    @staticmethod
    def public(rec):
        return {k[:-3] + "_ms" if k.endswith("_ns") else k:
                ms(v) if k.endswith("_ns") else v for k, v in rec.items()}

    def summary(self, ref, sequence):
        cgroup = _cpu_stat()
        delta = {}
        if "quota_cores" in cgroup:
            delta["quota_cores"] = cgroup["quota_cores"]
        for key in ("usage_usec", "nr_periods", "nr_throttled", "throttled_usec"):
            before, after = self.cgroup_start.get(key), cgroup.get(key)
            if before is not None and after is not None and after >= before:
                delta[key + "_delta"] = after - before
        cpu = {"process_ms": ms(process_time_ns() - self.cpu_start[0]),
               "loop_thread_ms": ms(thread_time_ns() - self.cpu_start[1])}
        if hasattr(os, "sched_getaffinity"):
            try:
                cpu["affinity_cores"] = len(os.sched_getaffinity(0))
            except OSError:
                pass
        try:
            # The current process only. Never enumerate thread identities or stacks.
            with open("/proc/self/status") as status:
                for line in status:
                    if line.startswith("Threads:"):
                        cpu["threads"] = int(line.split()[1])
                        break
        except (OSError, ValueError, IndexError):
            pass
        return {"version": 3, "diagnostic_ref": ref, "window": sequence,
                "window_start_epoch_ms": self.utc_start, "window_end_epoch_ms": time_ns() // 1_000_000,
                "elapsed_ms": ms(monotonic_ns() - self.started),
                "sessions": {"joined": self.joined, "finished": self.finished, "peak": self.active_peak},
                "counts": self.counts, "cpu": cpu, "cgroup_cpu": delta,
                "loop_lag": self.public(self.lag),
                "sync": {k: self.public(v) for k, v in self.sync.items()},
                "await": {k: self.public(v) for k, v in self.waits.items()},
                "resolver": {k: self.public(v) for k, v in self.resolver.items()},
                "authorization": dict(self.authorization)}


def compact_summary(summary):
    """Project only core operational counters; full v3 remains DEBUG-only.

    Missing values stay missing, not zero. No per-call data or new measurement.
    """
    result = {key: summary[key] for key in (
        "diagnostic_ref", "window", "window_start_epoch_ms", "window_end_epoch_ms",
        "elapsed_ms", "sessions", "counts", "cpu", "cgroup_cpu", "authorization",
    )}
    result.update(version=4, detail="compact")
    result["loop_lag"] = {key: summary["loop_lag"][key] for key in
                          ("count", "wall_max_ms") if key in summary["loop_lag"]}
    result["resolver"] = {
        name: {key: value[key] for key in ("count", "wall_max_ms") if key in value}
        for name, value in summary["resolver"].items() if name == "handler_ms"
    }
    result["await"] = {
        name: {key: value[key] for key in ("count", "wall_max_ms", "cpu_total_ms")
               if key in value}
        for name, value in summary["await"].items()
        if name in ("trace_persist_run", "trace_persist_return",
                    "stage_io_persist_run", "stage_io_persist_return",
                    "tool_io_persist_run", "tool_io_persist_return")
    }
    return result


class _Sampler:
    def __init__(self, loop):
        self.loop = loop
        self.sessions = set()
        self.ref = "gateway_" + uuid4().hex[:16]
        self.sequence = 1
        self.window = _Window()
        self.task = loop.create_task(self.run())

    def emit(self, logger):
        summary = self.window.summary(self.ref, self.sequence)
        # Keep one record per window, even with DEBUG enabled. The original
        # version 3 detail schema is retained for explicit troubleshooting.
        if not logger.isEnabledFor(logging.DEBUG):
            summary = compact_summary(summary)
        logger.info("Gateway hotpath timing %s", json.dumps(
            summary, separators=(",", ":")))

    async def run(self):
        while True:
            due = self.loop.time() + INTERVAL
            start = monotonic_ns()
            proc, thread = process_time_ns(), thread_time_ns()
            await asyncio.sleep(INTERVAL)
            now = monotonic_ns()
            late = max(0, self.loop.time() - due)
            w = self.window
            if w.record(w.lag, int(late * 1_000_000_000), now=now):
                # Same wake interval (includes scheduled sleep, not just lag).
                w.lag["peak_interval_wall_ns"] = now - start
                w.lag["peak_interval_process_cpu_ns"] = process_time_ns() - proc
                w.lag["peak_interval_loop_cpu_ns"] = thread_time_ns() - thread
            if now - w.started >= WINDOW_NS:
                self.emit(_logger)
                self.window = _Window()
                self.window.active_peak = len(self.sessions)
                self.sequence += 1


def active_sampler():
    """Capture the current observed cohort, never enable one for an HTTP request."""
    return _loops.get(asyncio.get_running_loop())


def record_resolver(sampler, timings, handler_ms):
    """Use existing measured TTS Resolver durations; no extra lookup or log.

    Scope is all authorized TTS Resolver requests completed in an active loop
    cohort, not an assertion of one-to-one matching to observed sessions.
    """
    if sampler is None or active_sampler() is not sampler:
        return
    w = sampler.window
    for name, value in ((k, timings.get(k)) for k in RESOLVER):
        if isinstance(value, (int, float)) and value >= 0:
            w.record(w.resolver.setdefault(name, {}), int(value * 1_000_000))
    w.record(w.resolver.setdefault("handler_ms", {}), int(handler_ms * 1_000_000))


class GatewayHotPath:
    def __init__(self, enabled=False):
        self.enabled = bool(enabled)
        self.diagnostic_ref = None
        self.sampler = None
        self.finished = False

    def start(self):
        if not self.enabled:
            return
        loop = asyncio.get_running_loop()
        sampler = _loops.get(loop)
        if sampler is None:
            sampler = _loops[loop] = _Sampler(loop)
        if len(sampler.sessions) >= MAX_SESSIONS:
            self.enabled = False
            return
        self.sampler = sampler
        self.diagnostic_ref = sampler.ref
        sampler.sessions.add(self)
        sampler.window.joined += 1
        sampler.window.active_peak = max(sampler.window.active_peak, len(sampler.sessions))

    @property
    def window(self):
        return self.sampler.window if self.enabled and self.sampler else None

    def count(self, name, n=1):
        w = self.window
        if w and name in COUNTS:
            w.counts[name] = w.counts.get(name, 0) + n

    def authorization_count(self, name):
        w = self.window
        if w and name in ("checks_started", "checks_completed"):
            w.authorization[name] = w.authorization.get(name, 0) + 1

    def authorization_phase(self, name, value):
        w = self.window
        if w and name in ("wake_lag", "queue", "run", "return"):
            total, peak = name + "_total_ms", name + "_max_ms"
            w.authorization[total] = w.authorization.get(total, 0) + value
            w.authorization[peak] = max(w.authorization.get(peak, 0), value)

    def frame(self, direction, kind):
        self.count(direction + ("_audio" if kind in (
            "input_audio_buffer.append", "response.output_audio.delta") else "_control"))

    def call(self, name, fn, *args, **kwargs):
        if self.window is None or name not in SYNC:
            return fn(*args, **kwargs)
        start = monotonic_ns()
        cpu = thread_time_ns()
        try:
            return fn(*args, **kwargs)
        finally:
            w = self.window
            if w:
                w.record(w.sync.setdefault(name, {}), monotonic_ns() - start, thread_time_ns() - cpu)

    async def wait(self, name, awaitable):
        if self.window is None or name not in WAIT:
            return await awaitable
        start = monotonic_ns()
        try:
            return await awaitable
        finally:
            w = self.window
            if w:
                w.record(w.waits.setdefault(name, {}), monotonic_ns() - start)

    @asynccontextmanager
    async def locked(self, name, lock):
        # Lock semantics unchanged; v1 measured no material lock waits.
        async with lock:
            yield

    async def persist(self, fn, *args, kind="trace_persist"):
        if self.window is None or kind not in PERSIST:
            return await asyncio.to_thread(fn, *args)
        queued = monotonic_ns()
        marks = {}

        def work():
            marks["start"] = monotonic_ns()
            cpu = thread_time_ns()
            try:
                return fn(*args)
            finally:
                marks["cpu"] = thread_time_ns() - cpu
                marks["end"] = monotonic_ns()
        try:
            return await self.wait(kind, asyncio.to_thread(work))
        finally:
            now = monotonic_ns()
            w = self.window
            if w and "end" in marks and marks["end"] <= now:
                for suffix, duration, cpu in (
                    ("_queue", marks["start"] - queued, None),
                    ("_run", marks["end"] - marks["start"], marks["cpu"]),
                    ("_return", now - marks["end"], None),
                ):
                    w.record(w.waits.setdefault(kind + suffix, {}), duration, cpu, now=now)

    def summary(self):
        w = self.window
        return w.summary(self.sampler.ref, self.sampler.sequence) if w else {}

    async def finish(self, logger):
        if self.finished:
            return
        self.finished = True
        sampler = self.sampler
        self.sampler = None
        self.enabled = False
        if sampler is None:
            return
        sampler.sessions.discard(self)
        sampler.window.finished += 1
        if not sampler.sessions:
            _loops.pop(sampler.loop, None)
            sampler.task.cancel()
            try:
                await asyncio.gather(sampler.task, return_exceptions=True)
            finally:
                sampler.emit(logger)
