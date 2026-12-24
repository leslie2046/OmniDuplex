"""Validated, read-only snapshots from deployment-owned inference monitors."""
import asyncio
from datetime import datetime, timezone
from typing import Literal

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .config import Settings, InferenceMonitor
from .models import User
from .model_display import PublicModels, local_models

PROFILES = {
    "e2e": ("omni",),
    "cascade_judge_9b": ("head", "asr", "judge", "llm", "talker", "code2wav"),
    "aura": ("head", "asr", "llm", "talker", "code2wav"),
}
API_WORKER_FIELDS = {"llm-api": "api_llm_worker", "asr-api": "api_asr_worker", "tts-api": "api_tts_worker"}
Profile = Literal["cascade_judge_9b", "aura", "e2e"]
Service = Literal["cascade", "aura", "minicpm-o"]
MAX_BYTES = 65536
MAX_AGE = 120


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Replica(StrictModel):
    id: str = Field(pattern=r"^[0-9a-f]{12}$")
    state: Literal["created", "running", "paused", "restarting", "removing", "exited", "dead"]
    health: Literal["healthy", "unhealthy", "starting"] | None
    restarts: int = Field(ge=0, le=2147483647)
    started_at: datetime | None

    @model_validator(mode="after")
    def timezone_required(self):
        if self.started_at is not None and self.started_at.utcoffset() is None:
            raise ValueError("Missing start timestamp timezone")
        return self


class Stage(StrictModel):
    service: Literal["head", "asr", "judge", "llm", "llm-api", "talker", "code2wav", "omni"]
    replicas: list[Replica] = Field(max_length=64)


class GPU(StrictModel):
    index: int = Field(ge=0, le=255)
    name: str = Field(min_length=1, max_length=120)
    device_ref: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    memory_total_mib: int | None = Field(ge=1, le=16777216)
    memory_used_mib: int | None = Field(ge=0, le=16777216)
    utilization_percent: int | None = Field(ge=0, le=100)
    temperature_c: int | None = Field(ge=-40, le=200)
    power_w: float | None = Field(ge=0, le=10000)

    @model_validator(mode="after")
    def printable(self):
        if not self.name.isprintable():
            raise ValueError("Invalid GPU name")
        return self


class NativeStageReadiness(StrictModel):
    stage_id: int = Field(ge=0, le=6)
    mode: Literal["coordinator", "local"]
    attached: int = Field(ge=0, le=64)
    routable: int = Field(ge=0, le=64)

    @model_validator(mode="after")
    def counts(self):
        if self.routable > self.attached:
            raise ValueError("Invalid routing count")
        return self


class NativeReadiness(StrictModel):
    version: Literal[1]
    sampled_at: float
    warmup_pending: bool
    stages: list[NativeStageReadiness] = Field(max_length=6)
    local_models: PublicModels | None = None


class ComputeMemory(StrictModel):
    gpu_index: int = Field(ge=0, le=255)
    processes: int = Field(ge=1, le=4096)
    known_memory_mib: int = Field(ge=0, le=68719476736)
    unknown_processes: int = Field(ge=0, le=4096)

    @model_validator(mode="after")
    def counts(self):
        if self.unknown_processes > self.processes or (
                self.unknown_processes == self.processes and self.known_memory_mib != 0):
            raise ValueError("Invalid process memory counts")
        return self


class StageComputeMemory(ComputeMemory):
    service: Literal["head", "asr", "judge", "llm", "llm-api", "talker", "code2wav", "omni"]


class StageMemory(StrictModel):
    sampled_at: float
    stages: list[StageComputeMemory] = Field(max_length=256)
    unattributed: list[ComputeMemory] = Field(max_length=64)


class Snapshot(StrictModel):
    version: Literal[1]
    profile: Profile
    sampled_at: datetime
    docker_status: Literal["ok", "unavailable", "profile_mismatch"]
    gpu_status: Literal["ok", "unavailable"]
    stages: list[Stage] = Field(max_length=7)
    gpus: list[GPU] = Field(max_length=64)
    api_llm_worker: list[Replica] | None = Field(default=None, max_length=64)
    api_asr_worker: list[Replica] | None = Field(default=None, max_length=64)
    api_tts_worker: list[Replica] | None = Field(default=None, max_length=64)
    native_readiness: NativeReadiness | None = None
    stage_memory: StageMemory | None = None

    @model_validator(mode="after")
    def coherent(self):
        if self.sampled_at.utcoffset() is None:
            raise ValueError("Missing sampling timestamp timezone")
        expected = list(PROFILES[self.profile]) if self.docker_status == "ok" else []
        if [stage.service for stage in self.stages] != expected:
            raise ValueError("Invalid stage inventory")
        if self.native_readiness is not None:
            native = self.native_readiness
            services = PROFILES[self.profile][1:]
            if (self.docker_status != "ok"
                    or [s.stage_id for s in native.stages] != list(range(len(services)))
                    or any(s.mode != "coordinator" for s in native.stages)
                    or not -5 <= native.sampled_at - self.sampled_at.timestamp() <= 30):
                raise ValueError("Invalid native readiness inventory")
        workers = [rows for field in API_WORKER_FIELDS.values() if (rows := getattr(self, field)) is not None]
        if workers and (self.profile != "cascade_judge_9b" or self.docker_status != "ok" or not all(workers)):
            raise ValueError("Invalid API worker inventory")
        replicas = [r.id for s in self.stages for r in s.replicas] + [r.id for rows in workers for r in rows]
        if len(replicas) > 64 or len(set(replicas)) != len(replicas):
            raise ValueError("Invalid replica inventory")
        refs = [g.device_ref for g in self.gpus if g.device_ref is not None]
        if (len({g.index for g in self.gpus}) != len(self.gpus) or len(set(refs)) != len(refs)
                or (self.gpu_status != "ok" and self.gpus)):
            raise ValueError("Invalid GPU inventory")
        if self.stage_memory is not None:
            mem = self.stage_memory
            indices = {g.index for g in self.gpus if g.device_ref}
            running = {s.service for s in self.stages if any(r.state == "running" for r in s.replicas)}
            keys = {(s.service,s.gpu_index) for s in mem.stages}
            unmatched = {s.gpu_index for s in mem.unattributed}
            if (self.docker_status != "ok" or self.gpu_status != "ok" or not indices
                    or len(keys) != len(mem.stages) or len(unmatched) != len(mem.unattributed)
                    or any(s.service not in running or s.gpu_index not in indices for s in mem.stages)
                    or not unmatched <= indices
                    or not -5 <= mem.sampled_at - self.sampled_at.timestamp() <= 30
                    or sum(s.processes for s in [*mem.stages,*mem.unattributed]) > 4096):
                raise ValueError("Invalid Stage memory inventory")
        return self


def service_replicas(snapshot, service):
    if snapshot is None or snapshot.docker_status != "ok":
        return []
    if service in API_WORKER_FIELDS:
        return getattr(snapshot, API_WORKER_FIELDS[service]) or []
    return next((s.replicas for s in snapshot.stages if s.service == service), [])


def known_service(profile, service):
    return service in PROFILES[profile] or (profile == "cascade_judge_9b" and service == "asr-api")


class MonitorView(BaseModel):
    id: str
    service: Service
    profile: Profile
    status: Literal["ok", "unreachable", "unauthorized", "invalid", "stale"]
    snapshot: Snapshot | None = None


class RuntimeInventory(BaseModel):
    shared_cascade: bool = False
    sampled_at: datetime
    monitors: list[MonitorView]


async def probe(name, monitor: InferenceMonitor, client, *, include_local_models=False):
    fields = dict(id=name, service=monitor.service, profile=monitor.profile)
    try:
        async with asyncio.timeout(3):
            endpoint = monitor.endpoint + ("?local_models=1" if include_local_models else "")
            async with client.stream("GET", endpoint,
                    headers={"Authorization":"Bearer " + monitor.token.get_secret_value(),
                             "Accept":"application/json", "Accept-Encoding":"identity"}) as response:
                if response.status_code == 404 and include_local_models:
                    return await probe(name, monitor, client)
                if response.status_code in (401, 403):
                    return MonitorView(**fields, status="unauthorized")
                if response.status_code != 200:
                    return MonitorView(**fields, status="unreachable")
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    return MonitorView(**fields, status="invalid")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > MAX_BYTES:
                        return MonitorView(**fields, status="invalid")
                    data.extend(chunk)
                snap = Snapshot.model_validate_json(data)
                if snap.profile != monitor.profile:
                    return MonitorView(**fields, status="invalid")
                age = (datetime.now(timezone.utc) - snap.sampled_at).total_seconds()
                if age < -10:
                    return MonitorView(**fields, status="invalid")
                if age > MAX_AGE:
                    return MonitorView(**fields, status="stale")
                if snap.native_readiness is not None and not -5 <= datetime.now(timezone.utc).timestamp() - snap.native_readiness.sampled_at <= 45:
                    snap.native_readiness = None
                if snap.native_readiness and snap.native_readiness.local_models is not None:
                    snap.native_readiness.local_models = local_models(snap.native_readiness.local_models)
                if snap.stage_memory is not None and not -5 <= datetime.now(timezone.utc).timestamp() - snap.stage_memory.sampled_at <= 60:
                    snap.stage_memory = None
                return MonitorView(**fields, status="ok", snapshot=snap)
    except (httpx.RequestError, TimeoutError):
        return MonitorView(**fields, status="unreachable")
    except (ValidationError, ValueError, TypeError, RecursionError):
        return MonitorView(**fields, status="invalid")


def runtime_router(cfg: Settings, admin):
    api = APIRouter()

    @api.get("/api/admin/inference/runtime")
    async def runtime(actor: User = Depends(admin)) -> RuntimeInventory:
        # All endpoints are fixed by deployment; no redirects, proxies, raw
        # responses, credentials or client-selected network targets.
        async with httpx.AsyncClient(timeout=2, follow_redirects=False, trust_env=False) as client:
            results = await asyncio.gather(*(probe(name, entry, client)
                for name, entry in sorted(cfg.inference_monitors.items())))
        return RuntimeInventory(shared_cascade=cfg.shared_cascade, sampled_at=datetime.now(timezone.utc), monitors=results)

    return api
