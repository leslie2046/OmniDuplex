"""Opt-in sentence forwarding over the native Duplex orchestrator.

The pinned upstream Qwen3-TTS codec terminal flag is historically named
JOYAI_FINISH_ON_NEXT_STOP_KEY. Only the shared data-entry constant is used;
there is no dependency on either JoyAI or AURA model plugins.
"""
from dataclasses import dataclass, field
from collections import deque
import time
from vllm_omni.engine.duplex.plugin import PartialStageForward
from vllm_omni.engine.duplex.sentence_tts import SentenceTtsOutput
from vllm_omni.entrypoints.openai.speech_text_splitter import SpeechTextSplitter
from omniduplex_native.text import output_text, completion, speech_prefix

PARTIAL = "cascade_tts_partial"
CLOSE = "cascade_tts_close"
LAST = "cascade_tts_last"


@dataclass
class SentenceQueue:
    splitter: object = field(default_factory=lambda: SpeechTextSplitter("sentence"))
    pending: deque = field(default_factory=deque)
    seen: str = ""
    busy: bool = False
    finished: bool = False
    closed: bool = False
    emitted: int = 0
    park_generation: int | None = None
    park_tokens: tuple = ()
    park_time: float = 0.0

    def feed(self, text, *, finished):
        if self.finished:
            return
        if not text.startswith(self.seen):
            if self.emitted:
                raise RuntimeError("LLM revised already forwarded speech")
            self.splitter = SpeechTextSplitter("sentence")
            self.pending.clear()
            self.seen = ""
        self.pending.extend(s for s in self.splitter.feed(text[len(self.seen):]) if s.strip())
        self.seen = text
        if finished:
            self.pending.extend(s for s in self.splitter.flush() if s.strip())
            self.finished = True

    def take(self):
        if self.busy or self.closed or not self.pending:
            return None
        self.busy = True
        self.emitted += 1
        return self.pending.popleft()

    def accept_park(self, generation, tokens, now):
        if not self.busy or self.closed:
            return False
        if generation is not None and self.park_generation == generation:
            return False
        if generation is None and tokens == self.park_tokens and now - self.park_time < 0.2:
            return False
        self.park_generation, self.park_tokens, self.park_time = generation, tokens, now
        self.busy = False
        return True


def _plan(req, state, llm, text, *, final=False, close=False, last=False, skip=False):
    info = req.prompt.setdefault("additional_information", {})
    info.update({PARTIAL: True, CLOSE: close, LAST: last})
    req.streaming.enabled = True
    if final or last:
        state.closed = True
    return PartialStageForward(
        output=SentenceTtsOutput(req.request_id, "" if skip else text),
        is_final_update=final, close_only=close, source_stage_id=llm,
    )


def plan_sentence_forward(stage_id, output, req, *, llm):
    if not getattr(req, "session_owned", False) or stage_id not in (llm, llm + 1):
        return None
    if req.final_stage_id < llm + 2:
        return None
    streaming = getattr(req, "streaming", None)
    states = getattr(streaming, "bridge_states", None)
    if not isinstance(states, dict):
        return None
    state = states.setdefault("omniduplex_sentence_tts", SentenceQueue())
    if state.closed:
        return None
    if stage_id == llm + 1:
        flag = getattr(output, "is_segment_finished", None)
        if flag is None:
            flag = getattr(streaming.segment(stage_id), "finished", False)
        if not flag:
            return None
        item = completion(output)
        generation = getattr(output, "segment_generation", None)
        if generation is None:
            generation = getattr(item, "segment_generation", None)
        generation = generation if type(generation) is int else None
        tokens = tuple(getattr(item, "cumulative_token_ids", None) or getattr(item, "token_ids", None) or ())
        if not state.accept_park(generation, tokens, time.monotonic()):
            return None
        text = state.take()
        if text:
            return _plan(req, state, llm, text, last=state.finished and not state.pending)
        if state.finished:
            return _plan(req, state, llm, "", final=True, close=True)
        return None

    finished = bool(getattr(output, "finished", False) or getattr(output, "is_segment_finished", False))
    state.feed(speech_prefix(output_text(output)), finished=finished)
    prior = state.emitted
    text = state.take()
    if text:
        # A subsequent sentence must be resumable even when the LLM has ended.
        final = state.finished and not state.pending and prior == 0
        last = state.finished and not state.pending and prior > 0
        return _plan(req, state, llm, text, final=final, last=last)
    if finished and state.busy:
        # Prevent the legacy whole-text forward while a sentence is speaking.
        return _plan(req, state, llm, "", skip=True)
    if finished and prior:
        return _plan(req, state, llm, "", final=True, close=True)
    return None
