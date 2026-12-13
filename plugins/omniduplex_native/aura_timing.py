"""AURA observations using the same request-local timing and OTLP exporter as Cascade."""
import time
import logging
from omniduplex_native.stage_timing import (has_pcm, llm_token_counts,
    talker_output_visible, talker_terminal_success)
from omniduplex_native.text import output_text
from omniduplex_native.telemetry import emit_request

logger = logging.getLogger(__name__)


def observe(plugin, stage_id, output, req_state, pool):
    state = plugin.data_plane._requests.get(req_state.request_id)
    if state is None or state.terminal:
        return
    now = time.perf_counter()
    try:
        layout = plugin.stages
        kind = None
        if stage_id == layout.code2wav:
            nonempty = has_pcm(output)
        elif stage_id == layout.talker:
            nonempty = talker_output_visible(pool, output)
            kind = "upstream_nonempty"
        else:
            nonempty = bool(output_text(output))
        segment_finished = getattr(output, "is_segment_finished", None)
        if segment_finished is None:
            segment_finished = bool(req_state.streaming.enabled and
                                    req_state.streaming.segment(stage_id).finished)
        finished = bool(getattr(output, "finished", False)) and not segment_finished
        state.timing.observe(stage_id, req_state.stage_submit_perf, now,
                             nonempty=nonempty, finished=finished, output_kind=kind)
        if stage_id == layout.aura:
            prompt_count, output_count = llm_token_counts(output)
            state.timing.observe_llm_tokens(stage_id, now, input_tokens=prompt_count,
                                            output_tokens=output_count)
            row = state.timing.stages.get(str(stage_id), {})
            if finished and not row.get("omni_llm_metrics_logged"):
                row["omni_llm_metrics_logged"] = True
                logger.info("AURA performance request=%s input_tokens=%s output_tokens=%s TPS=%s TPOT_ms=%s",
                            req_state.request_id, row.get("omni_llm_input_tokens"),
                            row.get("omni_llm_output_tokens"), row.get("omni_llm_tps"),
                            row.get("omni_llm_tpot_ms"))
    except Exception:
        # Diagnostics are never allowed to interrupt inference.
        return


def observe_raw(plugin, stage_id, eco, req_state):
    if stage_id != plugin.stages.talker:
        return
    try:
        state = plugin.data_plane._requests.get(req_state.request_id)
        if state is not None and not state.terminal and talker_terminal_success(eco):
            state.timing.observe(stage_id, req_state.stage_submit_perf,
                                 time.perf_counter(), finished=True, raw_terminal=True)
    except Exception:
        return


def snapshot(state, request_id, stages):
    try:
        return state.timing.codec_snapshot(request_id, stages.talker, stages.code2wav)
    except Exception:
        return state.timing.snapshot()


def retire(state, request_id, stages, outcome):
    if state is None:
        return
    roles = {"asr": stages.asr, "llm": stages.aura,
             "talker": stages.talker, "code2wav": stages.code2wav}
    if stages.judge is not None:
        roles["response_judge"] = stages.judge
    emit_request(request_id, state.timing, started_perf=state.started_perf,
                 started_ns=state.started_ns, roles=roles, outcome=outcome,
                 modalities=state.modalities, pipeline="aura")
