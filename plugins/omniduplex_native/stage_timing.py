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

    def observe(self, stage, submits, now, *, nonempty=False, finished=False):
        valid = {i: t for i, t in submits.items()
                 if isinstance(t, (int, float)) and math.isfinite(t) and 0 < t <= now}
        if not valid:
            return
        if self.origin is None:
            self.origin = min(valid.values())
        for i, t in valid.items():
            if t >= self.origin:
                self.stages.setdefault(str(i), {}).setdefault(
                    "omni_observed_submit_ms", (t - self.origin) * 1000)
        row = self.stages.setdefault(str(stage), {})
        elapsed = (now - self.origin) * 1000
        if nonempty:
            row.setdefault("omni_observed_first_ms", elapsed)
            row["omni_observed_last_ms"] = elapsed
        if finished:
            row.setdefault("omni_observed_finish_ms", elapsed)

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
