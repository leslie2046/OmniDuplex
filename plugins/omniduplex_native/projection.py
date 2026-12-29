"""Project ordinary LLM completions and native codec audio into Duplex events."""
from dataclasses import dataclass, field
from fractions import Fraction
import json
import time
from omniduplex_native.otel_logs import request_finished
from collections.abc import Mapping
import numpy as np
from vllm_omni.engine.duplex.contracts import duplex_resource_request_belongs_to_session, duplex_turn_id_from_request_id
from vllm_omni.engine.duplex.plugin import DuplexDataPlane
from vllm_omni.outputs.duplex import get_duplex_output_decision
from omniduplex_native.tts_text import spoken_text
from omniduplex_native.text import completion, output_text, speech_prefix, clean_reply
from omniduplex_native.tool_parser import extract_native_calls
from omniduplex_native.stage_timing import StageTiming
from omniduplex_native.stage_io import Capture, WIRE, fields


@dataclass
class Request:
    modalities: tuple = ("text", "audio")
    tools: list = field(default_factory=list)
    text: str = ""
    speech: str | None = field(default=None, repr=False)
    audio_sent: bool = False
    calls_emitted: bool = False
    timing: StageTiming = field(default_factory=StageTiming)
    started_perf: float = field(default_factory=time.perf_counter)
    input_source_id: int | None = None
    input_item_id: str | None = None
    tts_configuration: dict = field(default_factory=dict)
    stage_io: Capture | None = None
    audio_remainder_ms: Fraction = field(default_factory=Fraction)

    def audio_delta_ms(self, samples: int, rate: int) -> int:
        # Native adds integer deltas. Carry sub-ms samples across chunks so
        # sent_ms never exceeds a client's whole-ms ACK after full playback.
        elapsed = self.audio_remainder_ms + Fraction(samples * 1000, rate)
        duration, self.audio_remainder_ms = divmod(elapsed, 1)
        return duration


class CascadeDataPlane(DuplexDataPlane):
    def __init__(self, encode_audio):
        self.encode_audio = encode_audio
        self.requests = {}
        self.closed = set()
        self.tokenizer = None
        self.parser_name = None
        self.configure(2, 4)

    def configure(self, llm, codec, *, api_tts_stage=None):
        self.llm, self.codec = llm, codec
        self.api_tts_stage = api_tts_stage

    def set_request(self, request_id, modalities, tools, *, input_source_id=None, input_item_id=None):
        self.closed.discard(request_id)
        self.requests[request_id] = Request(tuple(modalities), list(tools), input_source_id=input_source_id, input_item_id=input_item_id)

    def begin_request(self, request_id):
        self.closed.discard(request_id)
        self.requests.setdefault(request_id, Request())

    def is_terminal(self, request_id):
        return request_id in self.closed

    def mark_terminal(self, request_id, *, outcome="closed"):
        state = self.requests.pop(request_id, None)
        self.closed.add(request_id)
        if state is not None:
            request_finished("cascade", state.started_perf, outcome)

    def close_stream(self, request_id):
        self.mark_terminal(request_id)

    def close_session(self, session_id, *, active_request_id=None):
        for request_id in list(self.requests):
            if request_id == active_request_id or duplex_resource_request_belongs_to_session(request_id, session_id):
                self.mark_terminal(request_id, outcome="session_closed")
        self.closed = {rid for rid in self.closed if not duplex_resource_request_belongs_to_session(rid, session_id)}

    def project(self, result, *, context=None):
        if not isinstance(result, dict):
            return
        for output in result.get("data_plane_outputs") or []:
            yield from self.project_output(output, context)

    def project_output(self, output, context):
        rid = getattr(output, "request_id", None)
        if not isinstance(rid, str) or rid in self.closed:
            return
        state = self.requests.get(rid)
        if state is None:
            return
        stage = getattr(output, "stage_id", None)
        inner = getattr(output, "request_output", None)
        finished = bool(getattr(output, "finished", False) or getattr(inner, "finished", False))
        turn = duplex_turn_id_from_request_id(rid)
        api_tts = bool(state.tts_configuration.get("route"))
        audio_stage = self.api_tts_stage if api_tts else self.codec

        def event(**fields):
            wire_input = {"omniduplex_input_item_id": state.input_item_id} if state.input_item_id else {}
            timing = state.timing.snapshot() if api_tts else state.timing.codec_snapshot(rid, self.llm + 1, self.codec)
            private = {}
            if state.stage_io is not None:
                try:
                    rows = state.stage_io.flush(rid, terminal=fields.get("end_of_turn") is True)
                    if rows:
                        private[WIRE] = rows
                except Exception:
                    pass
            return {"data_plane_request_id": rid, "model_turn_id": turn, **wire_input, "stage_metrics": timing,
                    **private, **fields}

        decision = get_duplex_output_decision(output)
        meta = getattr(decision, "metadata", {}) or {}
        if meta.get("model_listen"):
            # The native model channel owns terminal bookkeeping. Marking here
            # would make it discard the terminal event as already closed.
            source = meta.get("listen_source", "response_judge")
            yield event(stage_role="thinker", is_listen=True, text="", end_of_turn=True,
                        reason=source, listen_source=source,
                        model_listen=True, abort_data_plane_request=True)
            return
        if stage == self.llm:
            from omniduplex_native.reasoning_display import CLAIM, private_event
            summary = private_event(getattr(completion(output), CLAIM, None))
            if summary is not None:
                yield {"data_plane_request_id": rid, "model_turn_id": turn, CLAIM: summary}
                return
            raw = output_text(output)
            spoken = speech_prefix(raw)
            delta = spoken[len(state.text):] if spoken.startswith(state.text) else ""
            if delta:
                state.text = spoken
                yield event(stage_role="thinker", is_listen=False, text=delta, end_of_turn=False)
            if finished:
                api_calls = getattr(completion(output), "api_tool_calls", None)
                calls = [] if state.calls_emitted else (
                    api_calls if api_calls is not None else extract_native_calls(
                        clean_reply(raw), rid, state.tools, self.tokenizer, self.parser_name))
                state.calls_emitted = True
                if state.stage_io is not None:
                    try:
                        names = []
                        for call in calls:
                            if isinstance(call, Mapping):
                                name = call.get("name") or (call.get("function") or {}).get("name")
                                if isinstance(name, str):
                                    names.append(name[:128])
                        stage = state.stage_io
                        if names:
                            stage.output(self.llm, fields(("输出 · 工具调用", ", ".join(names))), finished=False)
                        if spoken:
                            stage.output(self.llm, fields(("Final Answer", spoken)), finished=True)
                        elif names:
                            stage.done.add(self.llm)
                    except Exception:
                        pass
                direct = "audio" not in state.modalities or not spoken_text(state.text, markdown=not api_tts)
                if calls:
                    for i, call in enumerate(calls):
                        yield event(stage_role="thinker", is_listen=False, end_of_turn=False,
                                    cascade_function_call=call, cascade_tool_ends_turn=direct and i == len(calls)-1)
                elif direct:
                    yield event(stage_role="thinker", is_listen=False, text="", end_of_turn=True,
                                abort_data_plane_request=True)
            return
        if stage != audio_stage:
            return
        if state.speech:
            yield event(stage_role="tts", is_listen=False, text=state.speech, direct_speech=True, end_of_turn=False)
            state.speech = ""
        mm = getattr(output, "multimodal_output", None) or getattr(completion(output), "multimodal_output", None) or {}
        if api_tts and finished and isinstance(mm, Mapping):
            from omniduplex_native.tts_performance import sanitize
            diagnostic = sanitize(mm.get("_omni_api_tts_performance"))
            if diagnostic:
                state.timing.stages.setdefault(str(stage), {}).update(diagnostic)
        audio = mm.get("audio") if isinstance(mm, Mapping) else None
        chunks = [] if audio is None else audio if isinstance(audio, (list, tuple)) else [audio]
        arrays = [np.asarray(chunk.detach().cpu().float().numpy() if hasattr(chunk, "detach") else chunk,
                             dtype=np.float32).reshape(-1) for chunk in chunks]
        samples = np.concatenate(arrays) if arrays else np.empty(0, dtype=np.float32)
        # Both the Code2Wav and API TTS streams carry new audio in each output.
        if samples.size and "audio" in state.modalities:
            sr = mm.get("sr", mm.get("sample_rate", mm.get("sample_rate_hz", 24000)))
            if isinstance(sr, (list, tuple)):
                sr = sr[0]
            sr = int(sr.item() if hasattr(sr, "item") else sr)
            if sr <= 0 or not np.isfinite(samples).all():
                raise ValueError("Invalid Code2Wav audio")
            fmt = getattr(context, "response_format", "pcm16")
            encoded = self.encode_audio(samples, sr, fmt, getattr(context, "speed", None))
            if encoded:
                state.audio_sent = True
                yield event(stage_role="tts", is_listen=False, audio_data=encoded, audio_format=fmt,
                            sample_rate_hz=sr, audio_duration_ms=state.audio_delta_ms(samples.size, sr),
                            audio_complete=finished, end_of_turn=finished, abort_data_plane_request=finished)
                if finished:
                    return
        if finished:
            yield event(stage_role="tts", is_listen=False, text="", audio_complete=True,
                        end_of_turn=True, abort_data_plane_request=True)
