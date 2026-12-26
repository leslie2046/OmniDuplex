"""One native Qwen3-TTS text input per duplex response."""
from dataclasses import dataclass, field
import json
import logging
import os

from omniduplex_native.tts_text import SpeechText
from omniduplex_native.text import output_text, speech_prefix
from omniduplex_native.api_tts_profile import REQUEST_KEY, SpeechUpdate


@dataclass
class TextStream:
    # Keep the raw cursor separate from audio admission. A formatting-only
    # prefix can advance the cursor without ever starting a Talker request.
    source: str = ""
    started: bool = False
    speech: SpeechText = field(default_factory=SpeechText)
    closed: bool = False

    def advance(self, text, final):
        if self.closed:
            return None
        # A byte-level decoder may end a partial UTF-8 character with U+FFFD.
        text = text.rstrip()
        if not final:
            text = text.rstrip("\ufffd").rstrip()
        if not text.startswith(self.source):
            raise ValueError("Cannot revise text already submitted to Talker")
        delta = text[len(self.source):]
        self.source = text
        self.closed = final
        delta = self.speech.feed(delta, final=final)
        if not self.started and not delta.strip():
            delta = ""
        self.started |= bool(delta)
        return delta if delta or (final and self.started) else None


@dataclass
class Append:
    token_ids: list[int]
    final: bool
    text: str = field(default="", compare=False)


async def submit_append(pool, request_id, update):
    from vllm_omni.engine.messages import TextInputUpdate

    if update.token_ids or update.final:
        await pool.append_text(TextInputUpdate(
            request_id=request_id, token_ids=update.token_ids, final=update.final))


async def route_native_append(orchestrator, stage_id, req, update):
    """Contain the known request-scoped rejection; never mask engine failures."""
    from vllm_omni.errors import OmniClientError
    from omniduplex_native.provider_turn_failure import TurnFailure

    rid = req.request_id
    if orchestrator.request_states.get(rid) is not req:
        # Cancellation may have retired the old request while the output was
        # already scheduled. Never send its tokens to a replacement owner.
        return False
    try:
        await submit_append(orchestrator.stage_pools[stage_id], rid, update)
    except OmniClientError as exc:
        # Exact request-specific utility rejection, not general engine/transport
        # death, an arbitrary client error, or a different request's error.
        if type(exc) is not OmniClientError or str(exc) != f"No active input stream for request {rid}":
            raise
        if not req.session_owned:
            raise
        if orchestrator.request_states.get(rid) is not req:
            return False
        capabilities = orchestrator.plugin.capabilities(
            max_sessions=orchestrator.duplex_session_config.max_sessions)
        if capabilities.supports_core_resumable_request:
            # The resident request is shared across turns; it cannot use the
            # ephemeral turn cleanup path without an additional contract.
            raise
        # Runner's known-turn failure handler verifies exact active/draining
        # ownership before emitting any event. For a retired request it only
        # cleans up that request. An active request gets a failed terminal
        # response; no late chunk, replay, or global shutdown.
        failure = TurnFailure("native_tts_input_stream_closed")
        handled = await orchestrator._handle_forward_failure(rid, stage_id, req, failure)
        if not handled:
            raise
        logging.getLogger(__name__).warning("Native TTS input stream no longer available; turn retired")
        return False
    current = orchestrator.request_states.get(rid) is req
    observe = getattr(orchestrator.plugin, "observe_stage_append", None)
    if current and update.text and callable(observe):
        observe(rid, stage_id, update.text)
    return current


def condition(info, output):
    ids = getattr(output, "omniduplex_input_ids", None)
    if ids:
        info["non_streaming_mode"] = [False]
        info["input_stream"] = {"token_ids": ids, "final": False}


def api_prompt(source_outputs, prompt=None, requires_multimodal_data=False):
    result = []
    for output in source_outputs:
        text = speech_prefix(output_text(output)).rstrip()
        if not text:
            continue
        payload = {"text": text, "final": getattr(output, "tts_final", True),
                   "session": getattr(output, "tts_session", output.request_id),
                   **getattr(output, "tts_configuration", {})}
        result.append({"prompt_token_ids": [0],
                       "additional_information": {REQUEST_KEY: json.dumps(payload, ensure_ascii=False)}})
    return result


def plan_api(stage_id, output, req, *, llm, terminal_only=False, configuration=None):
    if stage_id != llm or not req.session_owned or req.final_stage_id <= llm:
        return None
    # Worker owns rich-text parsing (also used for standalone synthesis).
    # Do not parse escaped HTML or inline labels twice.
    states = req.streaming.bridge_states
    if "omniduplex_tts" not in states:
        states["omniduplex_tts"] = TextStream(speech=SpeechText(markdown=False))
    stream = states["omniduplex_tts"]
    if stream.closed:
        return SpeechUpdate(req.request_id, "") if stream.started else None
    final = bool(getattr(output, "finished", False) or getattr(output, "is_segment_finished", False))
    if terminal_only and not final:
        return None
    text = speech_prefix(output_text(output))
    started = stream.started
    if final and not text.strip() and stream.source:
        text = stream.source
    delta = stream.advance(text, final)
    if delta is None:
        return None
    if started:
        return SpeechUpdate(req.request_id, delta, final)
    if not delta:
        return None
    from vllm_omni.engine.duplex.plugin import PartialStageForward
    from vllm_omni.engine.duplex.sentence_tts import SentenceTtsOutput

    view = SentenceTtsOutput(req.request_id, delta)
    view.tts_session = req.session_id
    view.tts_final = final
    view.tts_configuration = configuration or {}
    return PartialStageForward(output=view, is_final_update=True, source_stage_id=llm)


def plan(orchestrator, stage_id, output, req, *, llm, aura=False):
    if (stage_id != llm or not req.session_owned or req.final_stage_id <= llm
            or orchestrator._stage_receives_async_chunks(llm + 1)):
        return None
    states = req.streaming.bridge_states
    if "omniduplex_tts" not in states:
        states["omniduplex_tts"] = TextStream()
    stream = states["omniduplex_tts"]
    if stream.closed:
        return Append([], False) if stream.started else None
    final = bool(getattr(output, "finished", False) or getattr(output, "is_segment_finished", False))
    if aura:
        from vllm_omni.model_executor.models.aura_omni.duplex.sentence_tts import (
            stage1_tts_text, _note_talker_handoff)
        from vllm_omni.model_executor.stage_input_processors.aura_omni import (
            _speech_text, is_control_text_prefix, is_effectively_silent)

        raw = stage1_tts_text(orchestrator, output, cache=states.setdefault("aura_decode", {}),
                              aura_stage_id=llm)
        if "<" in raw.rsplit(">", 1)[-1]:
            raw = raw[:raw.rfind("<")]
        text = "" if is_control_text_prefix(raw) or is_effectively_silent(raw) else _speech_text(raw, incremental=True)
    else:
        text = speech_prefix(output_text(output))

    # Some providers deliver EOF as an empty terminal event.
    if final and not text and stream.source:
        text = stream.source
    started = stream.started
    # A terminal-only result can take the ordinary complete-prompt path.
    if final and not started:
        return None
    delta = stream.advance(text, final)
    if delta is None:
        return None
    from vllm.tokenizers import cached_tokenizer_from_config
    config = orchestrator.stage_pools[llm + 1].stage_vllm_config.model_config
    tokenizer = cached_tokenizer_from_config(config)
    ids = tokenizer.encode(delta, add_special_tokens=False) if delta else []
    if delta and not ids:
        raise ValueError("Talker tokenizer returned an empty text update")
    if started:
        return Append(ids, final, delta)

    from vllm_omni.engine.duplex.plugin import PartialStageForward
    from vllm_omni.engine.duplex.sentence_tts import SentenceTtsOutput

    if aura:
        _note_talker_handoff(orchestrator, req)
    view = SentenceTtsOutput(req.request_id, delta)
    view.omniduplex_input_ids = ids
    # The scheduler rejects resumable prompts. Text EOF travels separately
    # through append_text, even if the last chunk has no additional tokens.
    return PartialStageForward(output=view, is_final_update=True, source_stage_id=llm)


def aura_plan(plugin, orchestrator, stage_id, output, req):
    if os.getenv("OMNI_INCREMENTAL_TTS", "1") != "1" or stage_id != plugin.stages.aura:
        return None
    state = plugin.data_plane._requests.get(req.request_id)
    if state is None or not state.audio_output:
        return None
    info = req.prompt.get("additional_information") or {}
    if info.get("tts_task_type", "CustomVoice") != "CustomVoice":
        return None
    return plan(orchestrator, stage_id, output, req, llm=stage_id, aura=True)
