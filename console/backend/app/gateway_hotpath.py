"""Bounded, opt-in Gateway timing, no event/payload or identity logging.

One loop lag sampler per event loop, one fixed-size summary per observed
session. Wall durations and thread CPU durations are separate; awaited spans
are elapsed time, not CPU, and nested phases must not be summed.
"""
import asyncio
import json
from contextlib import asynccontextmanager
from time import monotonic_ns, thread_time_ns, time_ns
from uuid import uuid4

INTERVAL = .05
_BUCKETS = tuple((f"ge_{x}ms",x*1_000_000) for x in (1,5,20,50,100))
MAX_SESSIONS = 32
# Only constant names supplied by server callsites. Never use event type from wire
# as a metric name. No dynamic keys, payloads, IDs, or request headers.
SYNC = frozenset((
    "upload_json_parse", "upload_wire_normalize", "upload_guard", "upload_playground",
    "upload_native_validate_encode", "upload_native_json_encode", "upload_mcp_json_parse",
    "download_json_parse", "download_private_check", "download_private_extract", "download_json_encode",
    "download_guard", "download_public_projection", "download_wire_projection",
    "download_mcp_json_encode", "mcp_json_parse", "mcp_json_encode", "mcp_audio_decode",
    "trace_observe", "trace_audio_validate", "trace_audio_decode", "trace_upload", "trace_drain", "trace_live_event",
    "stage_io_observe", "playback_observe",
))
WAIT = frozenset((
    "upload_route_ready", "upstream_send", "client_send", "diagnostic_send",
    "upload_speech", "download_speech", "mcp_input", "mcp_send", "mcp_observe",
    "mcp_follow", "mcp_upload_lock", "mcp_download_lock", "trace_persist",
    "trace_persist_queue", "trace_persist_run", "trace_persist_return",
    "stage_io_persist","stage_io_persist_queue","stage_io_persist_run","stage_io_persist_return",
    "tool_io_persist","tool_io_persist_queue","tool_io_persist_run","tool_io_persist_return",
))
COUNTS = frozenset(("upload_audio","upload_control","download_audio","download_control",
                    "trace_persist_batches","trace_persist_rows","stage_io_persist_batches","stage_io_persist_rows",
                    "tool_io_persist_batches","tool_io_persist_rows"))
_loops = {}


def ms(ns):
    return round(ns/1_000_000, 3)


class _Sampler:
    def __init__(self,loop):
        self.loop=loop
        self.sessions=set()
        self.task=loop.create_task(self.run())

    async def run(self):
        while True:
            due=self.loop.time()+INTERVAL
            await asyncio.sleep(INTERVAL)
            late=max(0,self.loop.time()-due)
            now=monotonic_ns()
            for s in tuple(self.sessions):
                s._record(s.lag,int(late*1_000_000_000),now=now)


class GatewayHotPath:
    def __init__(self, enabled=False):
        self.enabled=bool(enabled)
        self.diagnostic_ref="gateway_"+uuid4().hex[:16] if self.enabled else None
        self.sampler=None
        self.started=monotonic_ns()
        self.utc_start=time_ns()//1_000_000
        self.sync={}
        self.waits={}
        self.counts={}
        self.lag={}
        self.finished=False

    def start(self):
        if not self.enabled:return
        loop=asyncio.get_running_loop()
        sampler=_loops.get(loop)
        if sampler is None:
            sampler=_loops[loop]=_Sampler(loop)
        if len(sampler.sessions)>=MAX_SESSIONS:
            self.enabled=False
            return
        self.sampler=sampler
        sampler.sessions.add(self)

    def _record(self, rec, wall, cpu=None, now=None):
        rec["count"]=rec.get("count",0)+1
        rec["wall_total_ns"]=rec.get("wall_total_ns",0)+wall
        if wall>=rec.get("wall_max_ns",-1):
            rec["wall_max_ns"]=wall
            rec["max_at_offset_ns"]=(now if now is not None else monotonic_ns())-self.started
            if cpu is not None:rec["cpu_at_wall_max_ns"]=cpu
        for key,threshold in _BUCKETS:
            rec[key]=rec.get(key,0)+int(wall>=threshold)
        if cpu is not None:
            rec["cpu_total_ns"]=rec.get("cpu_total_ns",0)+cpu
            rec["cpu_max_ns"]=max(rec.get("cpu_max_ns",0),cpu)

    def count(self,name,n=1):
        if self.enabled and name in COUNTS:
            self.counts[name]=self.counts.get(name,0)+n

    def frame(self,direction,kind):
        if self.enabled:
            self.count(direction+("_audio" if kind in ("input_audio_buffer.append","response.output_audio.delta") else "_control"))

    def call(self,name,fn,*args,**kwargs):
        if not self.enabled or name not in SYNC:return fn(*args,**kwargs)
        start=monotonic_ns();cpu=thread_time_ns()
        try:return fn(*args,**kwargs)
        finally:
            end=monotonic_ns()
            self._record(self.sync.setdefault(name,{}),end-start,thread_time_ns()-cpu,end)

    async def wait(self,name,awaitable):
        if not self.enabled or name not in WAIT:return await awaitable
        start=monotonic_ns()
        try:return await awaitable
        finally:
            end=monotonic_ns()
            self._record(self.waits.setdefault(name,{}),end-start,now=end)

    @asynccontextmanager
    async def locked(self,name,lock):
        if not self.enabled:
            async with lock:
                yield
            return
        # Time the real lock acquisition, not the whole protected block.
        await self.wait(name,lock.acquire())
        try:
            yield
        finally:
            lock.release()

    async def persist(self,fn,*args,kind="trace_persist"):
        """Time the existing to_thread dispatch and its actual execution/return.
        No extra database queries or changes to persistence/cancellation semantics.
        """
        if not self.enabled or kind not in ("trace_persist","stage_io_persist","tool_io_persist"):
            return await asyncio.to_thread(fn,*args)
        queued=monotonic_ns()
        marks={}
        def work():
            marks["start"]=monotonic_ns()
            try:return fn(*args)
            finally:marks["end"]=monotonic_ns()
        try:return await self.wait(kind,asyncio.to_thread(work))
        finally:
            now=monotonic_ns()
            if "end" in marks and marks["end"]<=now: # cancelled before completion => unobserved
                for name,duration in ((kind+"_queue",marks["start"]-queued),
                    (kind+"_run",marks["end"]-marks["start"]),(kind+"_return",now-marks["end"])):
                    self._record(self.waits.setdefault(name,{}),duration,now=now)

    @staticmethod
    def _public(rec):
        return {k[:-3]+"_ms" if k.endswith("_ns") else k:ms(v) if k.endswith("_ns") else v
                for k,v in rec.items()}

    def summary(self):
        return {"version":1,"diagnostic_ref":self.diagnostic_ref,"window_start_epoch_ms":self.utc_start,"window_end_epoch_ms":time_ns()//1_000_000,
            "elapsed_ms":ms(monotonic_ns()-self.started),"counts":dict(self.counts),
            "loop_lag":self._public(self.lag),"sync":{k:self._public(v) for k,v in self.sync.items()},
            "await":{k:self._public(v) for k,v in self.waits.items()}}

    async def finish(self,logger):
        if self.finished:return
        self.finished=True
        sampler=self.sampler
        self.sampler=None
        if sampler is not None:
            sampler.sessions.discard(self)
            if not sampler.sessions:
                _loops.pop(sampler.loop,None)
                sampler.task.cancel()
                await asyncio.gather(sampler.task,return_exceptions=True)
        if self.enabled:
            self.enabled=False
            logger.info("Gateway hotpath timing %s",json.dumps(self.summary(),separators=(",",":")))
