"""AURA session options shared by the pinned native plugin and ASR bridge."""
import math

SAMPLING_KEYS = ("temperature", "max_tokens", "top_p", "top_k", "min_p", "presence_penalty", "repetition_penalty")


def validated_options(config):
    from vllm_omni.engine.duplex.plugin import DuplexRuntimeConfigError
    extra = config.extra_body or {}
    result = {}
    for key in ("tts_speaker", "tts_language", "tts_instruct"):
        if key in extra:
            value = extra[key]
            if not isinstance(value, str) or len(value) > (1000 if key == "tts_instruct" else 128) or (key != "tts_instruct" and not value.strip()):
                raise DuplexRuntimeConfigError("Invalid " + key)
    limits = {"temperature": (0, 2), "max_tokens": (1, 1000000),
              "top_p": (0, 1), "top_k": (-1, 100000), "min_p": (0, 1),
              "presence_penalty": (0, 0), "repetition_penalty": (1, 1)}
    for key, (low, high) in limits.items():
        value = getattr(config, key, None) if key in ("temperature", "max_tokens") else extra.get(key)
        if value is None:
            continue
        if (type(value) not in (int, float) or not math.isfinite(value)
                or not low <= value <= high
                or (key in ("max_tokens", "top_k") and type(value) is not int)
                or (key in ("top_p", "top_k") and value == 0)):
            raise DuplexRuntimeConfigError("Invalid AURA " + key + "; two-token streaming requires neutral penalties")
        result[key] = value
    history = extra.get("aura_history_turns")
    if history is not None and (type(history) is not int or not 0 <= history <= 1000):
        raise DuplexRuntimeConfigError("Invalid aura_history_turns")
    rounds = extra.get("aura_max_tool_rounds", 5)
    if type(rounds) is not int or not 1 <= rounds <= 5:
        raise DuplexRuntimeConfigError("Invalid aura_max_tool_rounds")
    result["aura_max_tool_rounds"] = rounds
    result["aura_history_turns"] = history
    result["aura_audio_output"] = config.modalities is None or "audio" in config.modalities
    return result


def trim_history(history, limit, *, followup=False):
    """Count real user-turn groups, keep tool results with their initiating turn.
    The active tool chain is not a prior round and survives a zero limit.
    Preserve upstream video pruning and avoid splitting pairs/tool exchanges.
    """
    if limit is None:
        return
    starts = [i for i, m in enumerate(history.messages) if m.get("role") == "user"
              and not m.get("aura_tool_nudge")]
    keep = limit + int(followup)
    if keep == 0:
        history.messages.clear()
    elif len(starts) > keep:
        history.messages = history.messages[starts[-keep]:]
    elif starts and starts[0]:
        history.messages = history.messages[starts[0]:]
