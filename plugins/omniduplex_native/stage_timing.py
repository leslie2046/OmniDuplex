"""Request-local monotonic timing at the orchestrator output boundary.

These are observed output times, not GPU kernel times or connector delivery times.
The connector may bypass the orchestrator for codec chunks; missing is intentional.
"""
from collections.abc import Mapping
from dataclasses import dataclass, field
import math


@dataclass
class StageTiming:
    origin: float | None = None
    stages: dict = field(default_factory=dict)

    def seed_api_asr(self, interval):
        """Seed the same request clock with a completed remote recognition.

        Includes the Head-to-worker round trip, private lookup, PCM conversion
        and provider call. It is not provider compute time or streaming TTFT.
        A malformed or missing observation never fabricates a GPU stage.
        """
        if (self.origin is not None or not isinstance(interval, (list, tuple))
                or len(interval) != 2):
            return
        start, end = interval
        if (any(type(v) not in (int, float) or not math.isfinite(v) for v in interval)
                or not 0 < start <= end or end - start > 60):
            return
        elapsed = (end - start) * 1000
        self.origin = start
        self.stages["0"] = {
            "omni_api_asr_completed": True,
            "omni_api_asr_total_ms": elapsed,
            "omni_observed_submit_ms": 0.0,
            "omni_observed_first_ms": elapsed,
            "omni_observed_last_ms": elapsed,
            "omni_observed_finish_ms": elapsed,
        }

    def observe(self, stage, submits, now, *, nonempty=False, finished=False, output_kind=None, raw_terminal=False):
        valid = {i: t for i, t in submits.items()
                 if isinstance(t, (int, float)) and math.isfinite(t) and 0 < t <= now}
        if not valid:
            return
        if self.origin is None:
            self.origin = min(valid.values())
        for i, t in valid.items():
            if t >= self.origin and not (str(i) == "0" and self.stages.get("0", {}).get("omni_api_asr_completed")):
                self.stages.setdefault(str(i), {}).setdefault(
                    "omni_observed_submit_ms", (t - self.origin) * 1000)
        row = self.stages.setdefault(str(stage), {})
        if row.get("omni_api_asr_completed") is True:
            return
        elapsed = (now - self.origin) * 1000
        if nonempty:
            row.setdefault("omni_observed_first_ms", elapsed)
            row["omni_observed_last_ms"] = elapsed
            if output_kind is not None:
                row["omni_observed_output_kind"] = output_kind
        if raw_terminal:
            row.setdefault("omni_observed_raw_terminal_ms", elapsed)
        if finished:
            row.setdefault("omni_observed_finish_ms", elapsed)
        if "omni_observed_raw_terminal_ms" in row and "omni_observed_last_ms" in row:
            # The raw terminal is routed before its processed output in a poll.
            # Include any output from that poll in the observed completion.
            row["omni_observed_finish_ms"] = max(
                row["omni_observed_raw_terminal_ms"], row["omni_observed_last_ms"])

    def observe_llm_tokens(self, stage, now, *, input_tokens, output_tokens):
        """Cumulative engine token IDs, timed at the server output boundary.

        The first output can contain multiple tokens (e.g. speculative decode).
        Count only tokens after that first batch when calculating decode rate.
        """
        if self.origin is None:
            return
        row = self.stages.setdefault(str(stage), {})
        if input_tokens is not None:
            row["omni_llm_input_tokens"] = input_tokens
        if output_tokens is None:
            return
        previous = row.get("omni_llm_output_tokens", 0)
        if output_tokens < previous:
            # A reset is not a cumulative stream; avoid publishing a bogus rate.
            row["omni_llm_token_count_invalid"] = True
        if row.get("omni_llm_token_count_invalid"):
            for key in ("omni_llm_output_tokens", "omni_llm_decode_ms", "omni_llm_tps", "omni_llm_tpot_ms"):
                row.pop(key, None)
            return
        row["omni_llm_output_tokens"] = output_tokens
        if output_tokens <= previous:
            return
        elapsed = (now - self.origin) * 1000
        row.setdefault("omni_llm_first_token_ms", elapsed)
        row.setdefault("omni_llm_first_batch_tokens", output_tokens)
        row["omni_llm_last_token_ms"] = elapsed
        count = output_tokens - row["omni_llm_first_batch_tokens"]
        duration = elapsed - row["omni_llm_first_token_ms"]
        if count > 0 and duration > 0:
            row["omni_llm_decode_ms"] = duration
            row["omni_llm_tps"] = count * 1000 / duration
            row["omni_llm_tpot_ms"] = duration / count

    def codec_snapshot(self, rid, talker, codec):
        from omniduplex_native.codec_timing import read
        result = self.snapshot()
        if self.origin is None:
            return result
        # Same-host perf_counter is shared by the native worker processes.
        # Reject stale data or observations outside this request's lifetime.
        now = __import__("time").perf_counter()
        for stage, kind in ((talker, "frame"), (codec, "recv")):
            row = result.get(str(stage))
            if row is None:
                continue
            times = read(rid, kind)
            if times is None:
                continue
            first, last = times
            if not self.origin <= first <= last <= now:
                continue
            a, b = (first-self.origin)*1000, (last-self.origin)*1000
            if kind == "frame":
                if a < row.get("omni_observed_submit_ms", 0):
                    continue
                row["omni_codec_first_ms"] = a
                row["omni_codec_last_ms"] = b
            else:
                row["omni_codec_recv_ms"] = a
        return result

    def snapshot(self):
        return {key: dict(row) for key, row in self.stages.items()}


def _payloads(output):
    for item in (output, getattr(output, "request_output", None)):
        if item is None:
            continue
        for obj in (item, *(getattr(item, "outputs", None) or [])):
            mm = getattr(obj, "multimodal_output", None)
            if isinstance(mm, Mapping):
                yield mm


def _nonempty_array(value):
    if value is None:
        return False
    if isinstance(value, (list, tuple)):
        return any(_nonempty_array(v) for v in value)
    size = getattr(value, "numel", None)
    if callable(size):
        return size() > 0
    return bool(getattr(value, "size", 0))


def has_pcm(output):
    return any(_nonempty_array(mm.get("audio")) for mm in _payloads(output))


def has_codec(output):
    # Match the upstream Qwen3-TTS connector's valid frame filter.
    # Do not count prefill zero placeholders or the EOS sentinel as speech.
    import torch
    for mm in _payloads(output):
        nested = mm.get("codes")
        codes = mm.get("codes.audio")
        if codes is None and isinstance(nested, Mapping):
            codes = nested.get("audio")
        if not isinstance(codes, torch.Tensor) or not codes.numel():
            continue
        if codes.ndim == 1:
            codes = codes.unsqueeze(0)
        if codes.ndim != 2:
            continue
        if bool(((codes >= 0).all(dim=1) & codes.any(dim=1) &
                 (codes.max(dim=1).values < 2048)).any().item()):
            return True
    return False


def llm_token_counts(output):
    """Read IDs from the native cumulative completion, never re-tokenize text."""
    inner = getattr(output, "request_output", None)
    request = inner if inner is not None else output
    completions = getattr(request, "outputs", None)
    item = completions[0] if completions else request
    usage = getattr(item, "api_usage", None)
    if usage is not None:
        return usage
    prompt = getattr(request, "prompt_token_ids", None)
    if prompt is None:
        prompt = getattr(output, "prompt_token_ids", None)
    tokens = getattr(item, "cumulative_token_ids", None)
    if tokens is None:
        tokens = getattr(item, "token_ids", None)
    return (len(prompt) if prompt is not None else None,
            len(tokens) if tokens is not None else None)


def llm_api_usage(output):
    """Distinguish a completed remote LLM request from native token IDs."""
    inner = getattr(output, "request_output", None)
    request = inner if inner is not None else output
    completions = getattr(request, "outputs", None)
    item = completions[0] if completions else request
    if getattr(item, "api_request_completed", None) is not True:
        return None
    usage = getattr(item, "api_usage", None)
    if (isinstance(usage, (list, tuple)) and len(usage) == 2
            and all(type(v) is int and 0 <= v <= 10_000_000 for v in usage)):
        return tuple(usage)
    # Completed request observed; provider usage missing or invalid.
    return (None, None)


def llm_reasoning_observed(output):
    """A provider adapter's typed terminal observation, never raw thinking."""
    inner = getattr(output, "request_output", None)
    request = inner if inner is not None else output
    completions = getattr(request, "outputs", None)
    item = completions[0] if completions else request
    value = getattr(item, "api_reasoning_observed", None)
    return value if type(value) is bool else None


def talker_output_visible(pool, output):
    """Use the upstream StagePool predicate even when codec payloads travel directly.

    This is an observed engine output, not a verified valid codec frame.
    """
    return bool(pool.has_non_empty_output(output))


def talker_terminal_success(eco):
    """A raw request terminal, not a resumable sentence park or cancellation."""
    reason = getattr(eco, "finish_reason", None)
    return (not getattr(eco, "is_segment_finished", False)
            and getattr(reason, "name", None) in {"STOP", "LENGTH"})
