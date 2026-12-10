"""Project ordinary LLM completions and native codec audio into Duplex events."""
from dataclasses import dataclass, field
import hashlib
import json
import re
from collections.abc import Mapping
import numpy as np
from vllm_omni.engine.duplex.contracts import duplex_resource_request_belongs_to_session, duplex_turn_id_from_request_id
from vllm_omni.engine.duplex.plugin import DuplexDataPlane
from vllm_omni.outputs.duplex import get_duplex_output_decision
from omniduplex_native.text import completion, output_text, speech_prefix


def parse_calls(text, request_id, tools):
    # Qwen3 Hermes-format completion adapter; wire/tool lifecycle remains
    # framework-owned. Do not execute undeclared or malformed calls.
    names = {tool["function"]["name"] for tool in tools}
    result = []
    for index, match in enumerate(re.finditer(r"<tool_call>\s*(.*?)\s*</tool_call>", text, re.S)):
        try:
            value = json.loads(match.group(1))
            if not isinstance(value, dict) or value.get("name") not in names or not isinstance(value.get("arguments"), dict):
                continue
            digest = hashlib.sha256(f"{request_id}:{index}".encode()).hexdigest()[:24]
            result.append({"call_id": "call_" + digest, "name": value["name"],
                           "arguments": json.dumps(value["arguments"], ensure_ascii=False)})
        except (ValueError, TypeError):
            continue
    return result


@dataclass
class Request:
    modalities: tuple = ("text", "audio")
    tools: list = field(default_factory=list)
    text: str = ""
    offset: int = 0
    calls_emitted: bool = False


class CascadeDataPlane(DuplexDataPlane):
    def __init__(self, encode_audio):
        self.encode_audio = encode_audio
        self.requests = {}
        self.closed = set()
        self.configure(1, 3)

    def configure(self, llm, codec):
        self.llm, self.codec = llm, codec

    def set_request(self, request_id, modalities, tools):
        self.closed.discard(request_id)
        self.requests[request_id] = Request(tuple(modalities), list(tools))

    def begin_request(self, request_id):
        self.closed.discard(request_id)
        self.requests.setdefault(request_id, Request())

    def is_terminal(self, request_id):
        return request_id in self.closed

    def mark_terminal(self, request_id):
        self.requests.pop(request_id, None)
        self.closed.add(request_id)

    def close_stream(self, request_id):
        if request_id in self.requests:
            self.requests[request_id].offset = 0

    def close_session(self, session_id, *, active_request_id=None):
        for request_id in list(self.requests):
            if request_id == active_request_id or duplex_resource_request_belongs_to_session(request_id, session_id):
                self.requests.pop(request_id, None)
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
        state = self.requests.setdefault(rid, Request())
        stage = getattr(output, "stage_id", None)
        inner = getattr(output, "request_output", None)
        finished = bool(getattr(output, "finished", False) or getattr(inner, "finished", False))
        turn = duplex_turn_id_from_request_id(rid)

        def event(**fields):
            return {"data_plane_request_id": rid, "model_turn_id": turn, **fields}

        decision = get_duplex_output_decision(output)
        meta = getattr(decision, "metadata", {}) or {}
        if meta.get("model_listen"):
            self.mark_terminal(rid)
            yield event(stage_role="thinker", is_listen=True, text="", end_of_turn=True,
                        reason="response_judge", listen_source="response_judge",
                        model_listen=True, abort_data_plane_request=True)
            return
        if stage == self.llm:
            raw = output_text(output)
            spoken = speech_prefix(raw)
            delta = spoken[len(state.text):] if spoken.startswith(state.text) else ""
            if delta:
                state.text = spoken
                yield event(stage_role="thinker", is_listen=False, text=delta, end_of_turn=False)
            if finished:
                calls = [] if state.calls_emitted else parse_calls(raw, rid, state.tools)
                state.calls_emitted = True
                direct = "audio" not in state.modalities or not spoken.strip()
                if calls:
                    for i, call in enumerate(calls):
                        yield event(stage_role="thinker", is_listen=False, end_of_turn=False,
                                    cascade_function_call=call, cascade_tool_ends_turn=direct and i == len(calls)-1)
                elif direct:
                    self.mark_terminal(rid)
                    yield event(stage_role="thinker", is_listen=False, text="", end_of_turn=True,
                                abort_data_plane_request=True)
            return
        if stage != self.codec:
            return
        mm = getattr(output, "multimodal_output", None) or getattr(completion(output), "multimodal_output", None) or {}
        audio = next((mm[k] for k in ("audio", "model_outputs", "latent", "hidden") if k in mm), None) if isinstance(mm, Mapping) else None
        if audio is not None:
            if isinstance(audio, list) and len(audio) == 1:
                audio = audio[0]
            if hasattr(audio, "detach"):
                audio = audio.detach().cpu().float().numpy()
            samples = np.asarray(audio, dtype=np.float32).reshape(-1)
            count = len(samples)
            if count > state.offset:
                delta = samples[state.offset:]
                state.offset = count
            elif count < state.offset:
                delta = samples
                state.offset += count
            else:
                delta = samples[:0]
            sr = mm.get("sr", mm.get("sample_rate_hz", 24000))
            if isinstance(sr, list):
                sr = sr[0]
            sr = int(sr.item() if hasattr(sr, "item") else sr)
            fmt = getattr(context, "response_format", "pcm16")
            encoded = self.encode_audio(delta, sr, fmt, getattr(context, "speed", None)) if len(delta) else None
            if encoded:
                yield event(stage_role="tts", is_listen=False, audio=encoded, audio_format=fmt,
                            sample_rate_hz=sr, audio_duration_ms=round(len(delta)*1000/sr),
                            end_of_turn=finished, abort_data_plane_request=finished)
                if finished:
                    self.mark_terminal(rid)
                    return
        if finished:
            self.mark_terminal(rid)
            yield event(stage_role="tts", is_listen=False, text="", end_of_turn=True, abort_data_plane_request=True)
