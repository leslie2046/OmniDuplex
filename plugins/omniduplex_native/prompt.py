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
