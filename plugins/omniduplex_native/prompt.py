"""Native tokenizer rendering and bounded complete-turn history."""
from functools import lru_cache
import json
import logging

logger = logging.getLogger(__name__)

@lru_cache(maxsize=4)
def load_tokenizer(model, revision=None, trust_remote_code=False):
    from transformers import AutoTokenizer
    return AutoTokenizer.from_pretrained(model, revision=revision, trust_remote_code=trust_remote_code)

def complete_turns(history, history_turns=None):
    turns = []
    for msg in history:
        if msg["role"] == "user":
            turns.append([msg])
        elif turns:
            turns[-1].append(msg)
    # The last user-led group is the current turn.
    return turns if history_turns is None else turns[-(history_turns + 1):]

def native_prompt(tokenizer, system, history, tools, exchanges=(), *, budget, thinking=False, history_turns=None, capture=None):
    turns = complete_turns(history, history_turns)
    if not turns:
        raise ValueError("No user turn to render")
    suffix = []
    for batch in exchanges:
        calls = [{"id": r["call_id"], "type": "function", "function": {
            "name": r["name"], "arguments": json.loads(r["arguments"])}} for r in batch]
        suffix.append({"role": "assistant", "content": "", "tool_calls": calls})
        suffix.extend({"role": "tool", "tool_call_id": r["call_id"],
                       "name": r["name"], "content": r["output"]} for r in batch)
    def render():
        messages = [{"role": "system", "content": system}]
        messages.extend(m for turn in turns for m in turn)
        messages.extend(suffix)
        kwargs = {"tokenize": False, "add_generation_prompt": True, "enable_thinking": thinking}
        if tools:
            kwargs["tools"] = tools
        rendered = tokenizer.apply_chat_template(messages, **kwargs)
        size = len(tokenizer.encode(rendered, add_special_tokens=False))
        return rendered, size

    def observe():
        if capture is not None:
            try:
                from .stage_io import messages_fields
                capture.extend(messages_fields([{"role": "system", "content": system}, *[m for turn in turns for m in turn], *suffix]))
            except Exception:
                pass

    rendered, size = render()
    while size > budget and len(turns) > 1:
        turns.pop(0)
        rendered, size = render()
    if size <= budget:
        observe()
        return rendered

    # Preserve every call ID, name, argument and observation position. Only
    # compact tool outputs, never system instructions or the current user turn.
    observations = [m for m in suffix if m["role"] == "tool"]
    originals = [m["content"] for m in observations]
    original_size = size

    def compact_content(raw, limit):
        if len(raw) <= limit:
            return raw
        # A valid JSON envelope makes data loss explicit. Keep a preview
        # rather than an invalid partial JSON object or invented summary.
        return json.dumps({"truncated": True, "original_chars": len(raw),
                           "preview": raw[:limit]}, ensure_ascii=False,
                          separators=(",", ":"))

    # Try equal per-observation character caps; measure the actual rendered
    # token count each time, because chat templates add framing overhead.
    # Halving is conservative and bounded, including for CJK/escaped JSON.
    cap = max((len(raw) for raw in originals), default=0)
    while observations and cap > 0:
        cap //= 2
        for msg, raw in zip(observations, originals):
            msg["content"] = compact_content(raw, cap)
        rendered, size = render()
        if size <= budget:
            logger.warning("Compacted tool context: tokens=%d->%d budget=%d observations=%d preview_chars=%d",
                           original_size, size, budget, len(observations), cap)
            observe()
            return rendered
    raise ValueError(
        f"Current user turn, system prompt and tool context exceed LLM token budget "
        f"(required={size}, budget={budget}, tool_results={len(observations)})"
    )


def llm_prompt_budget(session_config, llm_stage_id, context_limit, *, remote=False):
    """Use the full per-stage snapshot, not the entry-stage SamplingParams."""
    stages = session_config.get("stage_sampling_params")
    if not isinstance(stages, (list, tuple)) or not 0 <= llm_stage_id < len(stages):
        raise ValueError("Missing native per-stage sampling parameters")
    max_tokens = getattr(stages[llm_stage_id], "max_tokens", None)
    if type(max_tokens) is not int or max_tokens <= 0:
        raise ValueError("LLM max_tokens must be a positive integer")
    if remote:
        # api_prompt bounds serialized input at 3 bytes per unit. The local
        # scheduler only sees a placeholder. The provider enforces total tokens.
        return 8192
    budget = context_limit - max_tokens
    if budget <= 0:
        raise ValueError("LLM max_tokens exceeds context budget")
    return budget
