"""Model-independent text handling and Qwen3 prompt rendering."""
import json
import re

DEFAULT_PROMPT = "You are a helpful voice assistant. Answer concisely and naturally."
TOOL_TAG = "<tool_call>"
TOOL_END = "</tool_call>"


def qwen_asr_text(text):
    """Decode Qwen3-ASR's explicit raw-output delimiter, not ordinary speech.

    The official parse_asr_output contract treats output without the
    <asr_text> token as plain transcription, even if it starts with
    "language ". Empty marked output is still an empty transcription.
    Provider APIs supplying already-decoded text use their own validator.
    https://github.com/QwenLM/Qwen3-ASR/blob/main/qwen_asr/inference/utils.py
    """
    text = text.strip()
    _, marker, spoken = text.partition("<asr_text>")
    return spoken.strip() if marker else text


# Compatibility for existing callers of the local Qwen decoder.
clean_asr = qwen_asr_text


def completion(output):
    inner = getattr(output, "request_output", None)
    if inner is not None and inner is not output:
        output = inner
    outputs = getattr(output, "outputs", None)
    return outputs[0] if isinstance(outputs, list) and outputs else output


def output_text(output):
    item = completion(output)
    return getattr(item, "cumulative_text", None) or getattr(item, "text", "") or ""


def clean_reply(text):
    text = re.sub(r"<think>.*?(?:</think>|$)", "", text, flags=re.S)
    return text.replace("<|im_end|>", "").replace("<|endoftext|>", "")


def speech_prefix(text):
    # Never expose unfinished tool syntax to text/audio. Keep only the
    # natural-language prefix before the first tool call.
    text = clean_reply(text)
    if TOOL_TAG in text:
        return text.split(TOOL_TAG, 1)[0]
    for tag in (TOOL_TAG, "<think>", "</think>", "<|im_end|>", "<|endoftext|>"):
        for size in range(min(len(text), len(tag) - 1), 0, -1):
            if text.endswith(tag[:size]):
                return text[:-size]
    return text


def safe_content(text):
    return str(text).replace("<|", "＜|")


def tool_json(value):
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")


def render_prompt(system, history, tools, exchanges=()):
    # Direct entry-stage prompts have no target tokenizer in plan_append.
    # This is Qwen3 ChatML, not a generic model-family renderer.
    system = safe_content(system)
    if tools:
        definitions = "\n".join(tool_json(t) for t in tools)
        system += ("\n\n# Tools\nYou may call functions. Signatures:\n<tools>\n" + definitions
                   + "\n</tools>\nFor each call output a JSON object with name and arguments inside "
                   "<tool_call> and </tool_call> tags. Do not speak tool syntax.")
    chunks = ["<|im_start|>system\n" + system + "<|im_end|>\n"]
    for message in history:
        role, content = message.get("role"), message.get("content")
        if role in {"user", "assistant"} and isinstance(content, str) and content.strip():
            chunks.append(f"<|im_start|>{role}\n{safe_content(content)}<|im_end|>\n")
    for batch in exchanges:
        calls, results = [], []
        for entry in batch:
            calls.append(TOOL_TAG + "\n" + tool_json({"name": entry["name"],
                         "arguments": json.loads(entry["arguments"])}) + "\n" + TOOL_END)
            results.append("<tool_response>\n" + safe_content(entry["output"]).replace("<", "＜").replace(">", "＞")
                           + "\n</tool_response>")
        chunks.extend(["<|im_start|>assistant\n" + "\n".join(calls) + "<|im_end|>\n",
                       "<|im_start|>user\n" + "\n".join(results) + "<|im_end|>\n"])
    return "".join(chunks) + "<|im_start|>assistant\n<think>\n\n</think>\n\n"
