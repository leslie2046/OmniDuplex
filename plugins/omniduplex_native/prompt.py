"""Native tokenizer rendering and bounded complete-turn history."""
from functools import lru_cache
import json

@lru_cache(maxsize=4)
def load_tokenizer(model, revision=None, trust_remote_code=False):
    from transformers import AutoTokenizer
    return AutoTokenizer.from_pretrained(model, revision=revision, trust_remote_code=trust_remote_code)

def complete_turns(history):
    turns = []
    for msg in history:
        if msg["role"] == "user":
            turns.append([msg])
        elif turns:
            turns[-1].append(msg)
    return turns

def native_prompt(tokenizer, system, history, tools, exchanges=(), *, budget, thinking=False):
    turns = complete_turns(history)
    if not turns:
        raise ValueError("No user turn to render")
    suffix = []
    for batch in exchanges:
        calls = [{"id": r["call_id"], "type": "function", "function": {
            "name": r["name"], "arguments": json.loads(r["arguments"])}} for r in batch]
        suffix.append({"role": "assistant", "content": "", "tool_calls": calls})
        suffix.extend({"role": "tool", "tool_call_id": r["call_id"],
                       "name": r["name"], "content": r["output"]} for r in batch)
    while True:
        messages = [{"role": "system", "content": system}]
        messages.extend(m for turn in turns for m in turn)
        messages.extend(suffix)
        kwargs = {"tokenize": False, "add_generation_prompt": True, "enable_thinking": thinking}
        if tools:
            kwargs["tools"] = tools
        rendered = tokenizer.apply_chat_template(messages, **kwargs)
        size = len(tokenizer.encode(rendered, add_special_tokens=False))
        if size <= budget:
            return rendered
        if len(turns) <= 1:
            raise ValueError("Current user turn, system prompt and tool context exceed LLM token budget")
        turns.pop(0)


def llm_prompt_budget(session_config, llm_stage_id, context_limit):
    """Use the full per-stage snapshot, not the entry-stage SamplingParams."""
    stages = session_config.get("stage_sampling_params")
    if not isinstance(stages, (list, tuple)) or not 0 <= llm_stage_id < len(stages):
        raise ValueError("Missing native per-stage sampling parameters")
    max_tokens = getattr(stages[llm_stage_id], "max_tokens", None)
    if type(max_tokens) is not int or max_tokens <= 0:
        raise ValueError("LLM max_tokens must be a positive integer")
    budget = context_limit - max_tokens
    if budget <= 0:
        raise ValueError("LLM max_tokens exceeds context budget")
    return budget
