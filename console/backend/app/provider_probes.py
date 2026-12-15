"""Bounded administrator model probes through the actual API LLM Stage.

The Console does not implement a second provider HTTP client. Only the
deployment-owned managed API Head is contacted, using the same signed route
as production. No prompts, tool output, credentials or error bodies are stored.
"""
import asyncio
import json
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session
from websockets.exceptions import WebSocketException

from .access import digest, lock_access
from .api_binding import MANAGED_REF, available
from .asr_binding import available_asr
from .asr_probe_client import MAX_AUDIO, run_asr_probe, validate_input
from .api_route_proof import attach
from .gateway_routing import database_now
from .models import Audit, ModelProvider, ProviderModel, ProviderModelProbe, User
from .native_probes import ProbeSocket, TIMEOUT, GUARD_SECONDS, COOLDOWN_SECONDS
from .probe_guard import probe_running
from .protocol import NATIVE_MODELS
from .rolling_guard import require_no_rolling
from .service_maintenance import lease_count, paused, unresolved_operations

ROOT = "/api/admin/providers/{provider_id}/models/{model_id}/probes"
Mode = Literal["text", "function", "tool_loop", "thinking", "asr"]
TOOL = "od_probe_echo"


class ProviderProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    mode: Mode
    confirm: Literal[True]
    audio_pcm16: str | None = Field(default=None, max_length=MAX_AUDIO, repr=False)
    expected_text: str | None = Field(default=None, max_length=256, repr=False)

    @model_validator(mode="after")
    def asr_input(self):
        if self.mode == "asr":
            validate_input(self.audio_pcm16, self.expected_text)
        elif self.audio_pcm16 is not None or self.expected_text is not None:
            raise ValueError("unexpected_asr_probe_input")
        return self


class ProviderProbeView(BaseModel):
    id: str
    model_id: str
    mode: Mode
    state: Literal["running", "passed", "failed", "unknown", "stale"]
    code: str | None
    provider_version: int
    model_version: int
    started_at: datetime
    finished_at: datetime | None
    first_output_ms: int | None
    total_ms: int | None


@dataclass(frozen=True)
class Result:
    code: str
    first_output_ms: int | None = None
    total_ms: int | None = None


def model_binding(db, cfg, model_id):
    binding = next(available(db, cfg, model_id), None)
    if (binding and binding.worker_route and binding.connection_ref == MANAGED_REF + model_id
            and binding.upstream == cfg.cascade_api_dynamic_upstream):
        return binding
    return None


def probe_binding(db, cfg, model_id, mode):
    if mode == "asr":
        return next(available_asr(db, cfg, model_id), None)
    return model_binding(db, cfg, model_id)


def target(binding):
    if binding is None:
        return None
    return digest(json.dumps([binding.upstream, binding.worker_route, binding.provider_version,
                              binding.model_version], separators=(",", ":")))


def view(row, stamp, binding):
    state, code = row.state, row.code
    if state == "running" and row.deadline <= stamp:
        state, code = "unknown", "worker_interrupted"
    if state != "running" and row.target_ref != target(binding):
        state, code = "stale", "route_changed"
    return ProviderProbeView(id=row.id, model_id=row.model_id, mode=row.mode, state=state,
        code=code, provider_version=row.provider_version, model_version=row.model_version,
        started_at=row.started_at, finished_at=row.finished_at,
        first_output_ms=row.first_output_ms, total_ms=row.total_ms)


def reasoning_observation(event):
    """Use only typed, request-local native observation; never inspect model text."""
    response = event.get("response")
    response = response if isinstance(response, dict) else {}
    for container in (response.get("metadata"), event.get("metadata"), event):
        if not isinstance(container, dict):
            continue
        omni = container.get("vllm_omni")
        trace = omni.get("omniduplex_request_trace") if isinstance(omni, dict) else None
        stages = trace.get("stages") if isinstance(trace, dict) else None
        if not isinstance(stages, dict):
            continue
        values = [row["omni_api_reasoning_observed"] for row in stages.values()
                  if isinstance(row, dict) and type(row.get("omni_api_reasoning_observed")) is bool]
        if len(values) == 1:
            return values[0]
    return None


async def generate(binding, signing_key, mode):
    marker = "OD" + secrets.token_hex(3).upper()
    start = first_output = None
    text = ""
    calls = {}
    response_id = None
    prior_response = None
    phase = "first"
    tool_result = None
    use_tool = mode in ("function", "tool_loop")
    model = NATIVE_MODELS["cascade-api"]
    tool = {"type": "function", "name": TOOL, "description": "Retrieve the result for the supplied marker.",
            "parameters": {"type": "object", "properties": {"marker": {"type": "string"}},
                           "required": ["marker"], "additionalProperties": False}}

    def elapsed():
        return round((time.monotonic() - start) * 1000) if start is not None else None

    def result(code):
        return Result(code, first_output, elapsed())

    async def send(ws, kind, **fields):
        await ws.send(json.dumps(dict(type=kind, event_id=secrets.token_hex(16), **fields)))

    async def receive(ws):
        message = json.loads(await ws.recv())
        if not isinstance(message, dict) or not isinstance(message.get("type"), str):
            raise ValueError
        return message

    try:
        async with asyncio.timeout(TIMEOUT):
            query = urlencode(dict(model=model, duplex=1, autostart=0))
            async with ProbeSocket(binding.upstream + "?" + query, proxy=None, open_timeout=5,
                                   close_timeout=1, max_size=262144, max_queue=8) as ws:
                instructions = ("Call od_probe_echo exactly once with the identifier as marker. "
                                "When the tool returns a JSON object, answer with its result field only."
                                if mode == "tool_loop" else
                                "Call od_probe_echo exactly once with the identifier as marker; do not answer in text."
                                if mode == "function" else "Return only the requested answer. No tools.")
                initial = {"type": "session.update", "event_id": secrets.token_hex(16),
                           "session": {"model": model, "modalities": ["text"], "instructions": instructions,
                           "tools": [tool] if use_tool else [], "max_tokens": 1024 if mode == "thinking" else 256,
                           "input_audio_format": "pcm16", "output_audio_format": "pcm16",
                           "sample_rate_hz": 16000, "turn_detection": None,
                           "extra_body": {"auto_response": False}}}
                attach(initial, binding, signing_key)
                await ws.send(json.dumps(initial))
                for _ in range(64):
                    message = await receive(ws)
                    if message["type"] == "error":
                        return result("native_error")
                    if message["type"] == "session.created":
                        break
                else:
                    return result("handshake_missing")

                start = time.monotonic()
                if mode == "thinking":
                    # A deterministic arithmetic question, not a request for reasoning text.
                    a, b, c = (secrets.randbelow(40) + 11 for _ in range(3))
                    prompt = f"Calculate ({a} * {b}) - {c}. Return only the integer."
                    expected_text = str(a * b - c)
                else:
                    prompt = ("Call od_probe_echo with marker " if use_tool
                              else "Return this identifier exactly: ") + marker
                    expected_text = marker
                await send(ws, "conversation.item.create", item={"id": "item_" + secrets.token_hex(16),
                    "type": "message", "role": "user", "content": [{"type": "input_text", "text": prompt}]})
                await send(ws, "response.create")
                for _ in range(512):
                    event = await receive(ws)
                    kind = event["type"]
                    response = event.get("response")
                    response = response if isinstance(response, dict) else {}
                    rid = event.get("response_id") or response.get("id")
                    if kind == "error":
                        return result("native_error")
                    if kind == "response.listen":
                        return result("no_response")
                    if phase == "awaiting_tool_ack":
                        # Match the tool result acknowledgement before starting a second request.
                        item = event.get("item")
                        status = event.get("event")
                        cid = next(iter(calls))
                        accepted = (kind in ("conversation.item.created", "conversation.item.added", "conversation.item.done")
                                    and isinstance(item, dict) and item.get("type") == "function_call_output"
                                    and item.get("call_id") == cid)
                        if kind == "duplex.function_call.settled" and isinstance(status, dict) and status.get("call_id") == cid:
                            if status.get("state") in ("cancelled", "timed_out"):
                                return result("tool_result_rejected")
                            accepted = status.get("state") == "accepted"
                        if accepted:
                            phase, response_id, text = "second", None, ""
                            await send(ws, "response.create")
                        elif kind == "response.created":
                            return result("unexpected_continuation")
                        continue
                    if kind == "response.created":
                        if response_id is not None or not isinstance(rid, str) or not rid or rid == prior_response:
                            return result("invalid_event")
                        response_id = rid
                    if rid is not None and response_id is not None and rid != response_id:
                        return result("invalid_event")
                    if kind in ("response.output_text.delta", "response.text.delta",
                                "response.output_audio_transcript.delta", "response.audio_transcript.delta"):
                        delta = event.get("delta")
                        if isinstance(delta, str) and delta:
                            if phase == "second" and (response_id is None or rid != response_id):
                                return result("invalid_event")
                            if mode in ("text", "thinking") and first_output is None:
                                first_output = elapsed()
                            text += delta
                            if len(text) > 4096:
                                return result("output_limit")
                    elif kind in ("response.output_item.added", "response.output_item.done",
                                  "response.function_call_arguments.delta", "response.function_call_arguments.done"):
                        item = event.get("item")
                        item = item if isinstance(item, dict) else {}
                        if kind.startswith("response.output_item") and item.get("type") != "function_call":
                            continue
                        if not use_tool or phase != "first":
                            return result("unexpected_tool")
                        if response_id is None or rid != response_id:
                            return result("invalid_event")
                        cid = event.get("call_id") or item.get("call_id")
                        if not isinstance(cid, str) or not 0 < len(cid) <= 256:
                            return result("invalid_event")
                        if calls and cid not in calls:
                            return result("unexpected_tool")
                        call = calls.setdefault(cid, {"name": "", "parts": "", "arguments": "", "complete": False})
                        name = event.get("name") or item.get("name")
                        if name is not None:
                            if name != TOOL:
                                return result("unexpected_tool")
                            call["name"] = name
                        args = event.get("arguments", item.get("arguments"))
                        if args is not None and not isinstance(args, str):
                            return result("invalid_event")
                        if args:
                            if call["complete"] and call["arguments"] != args:
                                return result("invalid_event")
                            call["arguments"] = args
                        if kind.endswith(".delta"):
                            if call["complete"] or not isinstance(event.get("delta"), str):
                                return result("invalid_event")
                            call["parts"] += event["delta"]
                        if max(len(call["arguments"]), len(call["parts"])) > 4096:
                            return result("output_limit")
                        if kind in ("response.output_item.done", "response.function_call_arguments.done"):
                            raw = call["arguments"] or call["parts"]
                            if call["name"] != TOOL or json.loads(raw) != {"marker": marker}:
                                return result("unexpected_tool")
                            call["arguments"], call["complete"] = raw, True
                            if first_output is None:
                                first_output = elapsed()
                    elif kind == "response.done":
                        if response.get("status") != "completed":
                            return result("incomplete")
                        if mode in ("text", "thinking"):
                            if text.strip() != expected_text or first_output is None:
                                return result("unexpected_text")
                            if mode == "thinking":
                                if response_id is None or rid != response_id:
                                    return result("invalid_event")
                                observed = reasoning_observation(event)
                                if observed is None:
                                    return result("reasoning_unavailable")
                                if not observed:
                                    return result("reasoning_not_observed")
                            return result("ok")
                        if phase == "second":
                            if response_id is None or rid != response_id:
                                return result("invalid_event")
                            return result("ok" if text.strip() == tool_result else "unexpected_continuation")
                        if (response_id is None or rid != response_id or len(calls) != 1
                                or not next(iter(calls.values()))["complete"]):
                            return result("missing_tool")
                        if mode == "function":
                            return result("ok")
                        # Only this local synthetic result is returned. Its random
                        # value is not in the first prompt or tool arguments.
                        cid = next(iter(calls))
                        tool_result = "RESULT-" + secrets.token_hex(8).upper()
                        prior_response = response_id
                        phase = "awaiting_tool_ack"
                        await send(ws, "conversation.item.create", item={
                            "type": "function_call_output", "call_id": cid,
                            "output": json.dumps({"result": tool_result})})
                return result("event_limit")
    except TimeoutError:
        return result("timeout")
    except (OSError, WebSocketException):
        return result("connection_failed")
    except (ValueError, TypeError, KeyError, RecursionError):
        return result("invalid_event")


def provider_probe_router(cfg, database, admin):
    api = APIRouter()

    def owned(db, actor, provider_id, model_id):
        row = db.execute(select(ProviderModel, ModelProvider)
            .join(ModelProvider, ModelProvider.id == ProviderModel.provider_id)
            .where(ModelProvider.issuer == actor.issuer, ModelProvider.id == provider_id,
                   ProviderModel.id == model_id, ModelProvider.preset_id.is_not(None))).one_or_none()
        if row is None:
            raise HTTPException(404, "unknown_model")
        return row

    @api.get(ROOT)
    def model_probes(provider_id: str, model_id: str, actor: User = Depends(admin),
                     db: Session = Depends(database)) -> list[ProviderProbeView]:
        owned(db, actor, provider_id, model_id)
        stamp = database_now(db)
        rows = db.scalars(select(ProviderModelProbe).where(
            ProviderModelProbe.issuer_ref == digest(actor.issuer),
            ProviderModelProbe.model_id == model_id).order_by(ProviderModelProbe.mode))
        return [view(row, stamp, probe_binding(db, cfg, model_id, row.mode)) for row in rows]

    @api.post(ROOT)
    async def run_model_probe(provider_id: str, model_id: str, value: ProviderProbeRequest,
                              actor: User = Depends(admin), db: Session = Depends(database)) -> ProviderProbeView:
        lock_access(db)
        model, provider = owned(db, actor, provider_id, model_id)
        actor_id = actor.id
        issuer_ref = digest(actor.issuer)
        binding = probe_binding(db, cfg, model_id, value.mode)
        key = (issuer_ref, model_id, value.mode)
        stamp = database_now(db)
        previous = db.scalar(select(ProviderModelProbe).where(ProviderModelProbe.issuer_ref == issuer_ref,
            ProviderModelProbe.model_id == model_id, ProviderModelProbe.id == value.id).limit(1))
        if previous:
            if (previous.actor_id, previous.mode) != (actor_id, value.mode):
                raise HTTPException(409, "idempotency_conflict")
            return view(previous, stamp, binding)
        if binding is None:
            raise HTTPException(409, "provider_probe_unavailable")
        if value.mode == "thinking" and model.enable_thinking is not True:
            raise HTTPException(409, "provider_thinking_not_enabled")
        if value.mode in ("function", "tool_loop") and provider.preset_id == "deepseek" and model.enable_thinking is True:
            raise HTTPException(409, "provider_thinking_tools_unsupported")
        require_no_rolling(db, cfg)
        if not paused(db, cfg, "cascade-api") or lease_count(db, cfg, "cascade-api"):
            raise HTTPException(409, "maintenance_draining")
        if unresolved_operations(db, cfg, "cascade-api"):
            raise HTTPException(409, "maintenance_operation_unresolved")
        if probe_running(db, cfg):
            raise HTTPException(409, "probe_in_progress")
        row = db.get(ProviderModelProbe, key)
        # Rate limit across both modes and all models in the issuer.
        recent = db.scalar(select(ProviderModelProbe.id).where(
            ProviderModelProbe.issuer_ref == issuer_ref,
            ProviderModelProbe.started_at > stamp - timedelta(seconds=COOLDOWN_SECONDS)).limit(1))
        if recent:
            raise HTTPException(409, "probe_cooldown")
        if row is None:
            row = ProviderModelProbe(issuer_ref=issuer_ref, model_id=model_id, mode=value.mode)
            db.add(row)
        row.target_ref = target(binding)
        row.id, row.actor_id = value.id, actor_id
        row.provider_version, row.model_version = binding.provider_version, binding.model_version
        row.state, row.code = "running", None
        row.started_at, row.deadline = stamp, stamp + timedelta(seconds=GUARD_SECONDS)
        row.finished_at = row.first_output_ms = row.total_ms = None
        db.add(Audit(actor_id=actor_id, user_id=actor_id, action="provider.model.probe.request",
            after=json.dumps(dict(id=value.id, model_id=model_id, mode=value.mode)), request_id=secrets.token_hex(16)))
        # Persist the exclusion guard before IO. Other administrators cannot
        # resume/restart the service, change this route, or delete the model.
        db.commit()
        try:
            if value.mode == "asr":
                code, elapsed = await run_asr_probe(binding, cfg.cascade_api_route_secret.get_secret_value(),
                                                    value.audio_pcm16, value.expected_text)
                outcome = Result(code, None, elapsed)
            else:
                outcome = await generate(binding, cfg.cascade_api_route_secret.get_secret_value(), value.mode)
        except Exception:
            outcome = Result("probe_failed")
        lock_access(db)
        row = db.get(ProviderModelProbe, key, populate_existing=True)
        stamp = database_now(db)
        if row is None:
            raise HTTPException(409, "provider_probe_unavailable")
        live = probe_binding(db, cfg, model_id, value.mode)
        if row.id == value.id and row.state == "running" and stamp < row.deadline:
            row.state = ("passed" if outcome.code == "ok" else
                         "unknown" if outcome.code == "reasoning_unavailable" else "failed")
            row.code = outcome.code
            row.finished_at = stamp
            row.first_output_ms, row.total_ms = outcome.first_output_ms, outcome.total_ms
            db.add(Audit(actor_id=actor_id, user_id=actor_id, action="provider.model.probe.observe",
                after=json.dumps(dict(id=value.id, model_id=model_id, mode=value.mode,
                                      state=row.state, code=row.code)), request_id=secrets.token_hex(16)))
            db.commit()
        return view(row, stamp, live)

    return api
