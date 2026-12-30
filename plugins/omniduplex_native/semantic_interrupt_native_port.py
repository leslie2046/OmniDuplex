"""Isolated single-stage submissions for a pinned Native duplex runner.

Install on the orchestrator owner loop, ahead of projection. Pass model-owned
ASR/Judge prompt builders: this port accepts no browser prompt or route and
never allows the submitter to choose a downstream stage. Keep this hook out of
public capability negotiation until the mailbox lifecycle is wired.
"""
import asyncio
import logging
import uuid
from time import perf_counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .semantic_interrupt import Probe
from .request_trace import request_trace_snapshot
from .stage_io import ENABLED, PROMPT_FIELDS, fields, snapshot


log = logging.getLogger(__name__)
_CLEANUP_SECONDS = 3.0


@dataclass(frozen=True, slots=True)
class NativeBindings:
    request_id: Callable
    context: Callable
    submission: Callable

    @classmethod
    def pinned(cls):
        from vllm_omni.engine.duplex.contracts import (
            DuplexStageRequestContext,
            DuplexStageSubmission,
            duplex_resource_request_id,
        )

        return cls(duplex_resource_request_id, DuplexStageRequestContext, DuplexStageSubmission)


@dataclass(slots=True)
class Awaited:
    stage_id: int
    fence: object
    done: asyncio.Future
    submitted_at: float | None = None
    finished_at: float | None = None


class NativeSemanticProbeStages:
    """One isolated ASR and one isolated Judge request per overlap preflight."""

    def __init__(self, ctx, *, asr_stage: int, judge_stage: int,
                 asr_prompt: Callable[[Probe], Mapping[str, Any]],
                 judge_prompt: Callable[[Probe, str], Mapping[str, Any]],
                 asr_text: Callable[[Any], str | None],
                 judge_text: Callable[[Any], str | None],
                 bindings: NativeBindings | None = None,
                 remote_transcribe: Callable[[Probe], Awaitable[str | None]] | None = None,
                 clock: Callable[[], float] = perf_counter):
        if (
            type(asr_stage) is not int or type(judge_stage) is not int
            or not 0 <= asr_stage < judge_stage < ctx.stage_port.stage_count
        ):
            raise ValueError("invalid_semantic_probe_stages")
        self.ctx = ctx
        self.asr_stage = asr_stage
        self.judge_stage = judge_stage
        self.asr_prompt = asr_prompt
        self.judge_prompt = judge_prompt
        self.asr_text = asr_text
        self.remote_transcribe = remote_transcribe
        self.judge_text = judge_text
        self.bindings = bindings or NativeBindings.pinned()
        self.waiting: dict[str, Awaited] = {}
        self.clock = clock
        self.observations: list[dict] = []
        self._starts: list[float] = []
        self.stage_io_observations: list[dict] = []

    def offer_output(self, request_id: str, *, stage_id: int, fence: object,
                     finished: bool, output: Any) -> bool:
        """Intercept before the regular memory/response projector or forwarding."""
        slot = self.waiting.get(request_id)
        if slot is None:
            return False
        if finished and stage_id == slot.stage_id and fence == slot.fence and not slot.done.done():
            slot.finished_at = self.clock()
            slot.done.set_result(output)
        return True

    def offer_error(self, request_id: str) -> bool:
        slot = self.waiting.get(request_id)
        if slot is None:
            return False
        if not slot.done.done():
            slot.done.set_exception(RuntimeError("semantic_probe_stage_failed"))
        return True

    async def transcribe_only(self, probe: Probe) -> str | None:
        if self.remote_transcribe is not None:
            if not self._is_current(probe):
                raise RuntimeError("semantic_probe_not_current")
            started = self.clock()
            transcript = await self.remote_transcribe(probe)
            ended = self.clock()
            if not self._is_current(probe):
                raise RuntimeError("semantic_probe_not_current")
            if isinstance(transcript, str) and transcript.strip():
                self._observed("semantic-api-asr:" + probe.request_id, self.asr_stage, started, ended, api=True)
                self._observe_io("semantic-api-asr:" + probe.request_id, self.asr_stage, {}, transcript)
            return transcript
        return self.asr_text(await self._submit(probe, self.asr_stage, self.asr_prompt(probe)))

    async def judge_only(self, probe: Probe, transcript: str) -> str | None:
        return self.judge_text(await self._submit(probe, self.judge_stage, self.judge_prompt(probe, transcript)))

    def _observed(self, request_id, stage_id, started, ended, *, api=False):
        # A completed auxiliary request has its own zero point. No measurement
        # from another request, GPU kernel, or guessed first-output boundary.
        if started is None or ended is None or not 0 <= ended - started <= 60:
            return
        elapsed = (ended - started) * 1000
        row = {"omni_observed_submit_ms": 0.0, "omni_observed_finish_ms": elapsed}
        if api:
            row.update(omni_api_asr_completed=True, omni_api_asr_total_ms=elapsed,
                       omni_observed_first_ms=elapsed, omni_observed_last_ms=elapsed)
        self._record(request_id, stage_id, started, row)

    def _record(self, request_id, stage_id, started, row):
        snapshot = request_trace_snapshot({"data_plane_request_id": request_id,
                                           "stage_metrics": {str(stage_id): row}})
        if snapshot is not None and len(self.observations) < 2:
            self.observations.append(snapshot)
            self._starts.append(started)

    def timed_requests(self):
        # Relative ages only. The Head and Gateway do not share a clock.
        now = self.clock()
        return [{**snapshot, "submit_age_ms": (now - started) * 1000}
                for snapshot, started in zip(self.observations, self._starts, strict=True)]

    def _observe_io(self, request_id, stage_id, prompt, output):
        try:
            if getattr(self.ctx.session, "runtime_config", {}).get(ENABLED) is not True:
                return
            if stage_id == self.asr_stage:
                entries = fields(("输入", "[音频]"), ("输出", output))
            else:
                entries = list(prompt.get(PROMPT_FIELDS, []))
                entries += fields(("输出 · 判定结果", output))
            row = snapshot(request_id, stage_id, entries,
                           "recorded" if any(f["label"] == "输入" for f in entries) and isinstance(output, str) else "partial")
            if row and len(self.stage_io_observations) < 2:
                self.stage_io_observations.append(row)
        except Exception:
            log.warning("semantic interrupt stage observation unavailable")

    def _is_current(self, probe: Probe) -> bool:
        session = self.ctx.session
        return (
            not self.ctx.run.closing
            and session.epoch == probe.owner.epoch
            and session.config_revision == probe.owner.config_revision
        )

    async def _submit(self, probe: Probe, stage_id: int, prompt: Mapping[str, Any], *,
                      sampling_transform=None, observe=True, request_role="auxiliary-semantic") -> Any:
        if self.waiting or not self._is_current(probe):
            raise RuntimeError("semantic_probe_not_current")
        session, stage_port, manager = self.ctx.session, self.ctx.stage_port, self.ctx.manager
        fence = session.fence
        request_id = self.bindings.request_id(fence, f"{request_role}-{uuid.uuid4().hex}")
        stage_sampling = tuple(manager.sampling_params_for(session))
        if sampling_transform is not None:
            stage_sampling = sampling_transform(stage_sampling, stage_id)
        context = self.bindings.context(
            request_id=request_id, session_id=session.session_id, fence=fence,
            stage_id=stage_id, final_stage_id=stage_id,
            config_generation=session.config_generation, sampling_params=stage_sampling,
        )
        slot = Awaited(stage_id, fence, asyncio.get_running_loop().create_future())
        self.waiting[request_id] = slot
        key = (stage_id, request_id)
        try:
            session.reserve_stage_request(stage_id, request_id, fence=fence)
            session.request_resources[key].submitted = True
            stage_port.ensure_request(context)
            manager.register_request(request_id, session.session_id)
            slot.submitted_at = self.clock()
            submitted = await stage_port.submit(
                self.bindings.submission(context, prompt, already_submitted=False, resumable=False),
            )
            if submitted.request_id != request_id or submitted.stage_id != stage_id:
                raise RuntimeError("semantic_probe_stage_mismatch")
            try:
                result = await slot.done
            except (asyncio.CancelledError, Exception):
                # The Stage acknowledged submission. Preserve that fact, but
                # never turn a timeout or error into a completion timestamp.
                if observe and self._is_current(probe):
                    self._record(request_id, stage_id, slot.submitted_at, {"omni_observed_submit_ms": 0.0})
                raise
            if not self._is_current(probe):
                raise RuntimeError("semantic_probe_not_current")
            if observe:
                self._observed(request_id, stage_id, slot.submitted_at, slot.finished_at)
            if observe and getattr(session, "runtime_config", {}).get(ENABLED) is True:
                try:
                    self._observe_io(request_id, stage_id, prompt,
                                     (self.asr_text if stage_id == self.asr_stage else self.judge_text)(result))
                except Exception:
                    log.warning("semantic interrupt stage observation unavailable")
            return result
        finally:
            self.waiting.pop(request_id, None)
            if slot.done.done() and not slot.done.cancelled():
                slot.done.exception()
            elif not slot.done.done():
                slot.done.cancel()
            if key in session.request_resources:
                # Preserve ownership for the Native teardown retry if cleanup
                # fails. The auxiliary-ID prefix keeps late output private.
                cleanup = asyncio.create_task(
                    asyncio.wait_for(stage_port.cleanup([request_id], abort=True), _CLEANUP_SECONDS),
                )
                cancelled = False
                try:
                    while not cleanup.done():
                        try:
                            await asyncio.shield(cleanup)
                        except asyncio.CancelledError:
                            cancelled = True
                    cleanup.result()
                except Exception:
                    log.warning("semantic interrupt probe cleanup failed")
                else:
                    session.request_resources.pop(key, None)
                    manager.unregister_request(request_id)
                if cancelled:
                    raise asyncio.CancelledError
