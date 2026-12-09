"""Pure formatting helpers for the native cascade's bounded judge context."""
import json

EMPTY_THINK = "<think>\n\n</think>\n\n"
CONTEXT_CHARS = 256


def ensure_non_thinking_prefix(prompt):
    return prompt if prompt.endswith(EMPTY_THINK) else prompt + EMPTY_THINK


def _safe_text(value):
    # Do not let transcript/history supply ChatML control tokens.
    return value.replace("<", "＜").replace(">", "＞")


def last_spoken_pair(messages):
    # Use one adjacent committed user/assistant pair, never tool results or
    # pending turns. Skip silent assistant responses.
    for index in range(len(messages) - 1, 0, -1):
        user, assistant = messages[index - 1:index + 1]
        if user.get("role") != "user" or assistant.get("role") != "assistant":
            continue
        question, answer = user.get("content"), assistant.get("content")
        if not isinstance(question, str) or not isinstance(answer, str):
            continue
        answer = answer.removeprefix("<|respond|>").strip()
        if not question.strip() or not answer or answer == "<|silent|>" or "<tool_call>" in answer:
            continue
        return {"user": _safe_text(question[-CONTEXT_CHARS:]),
                "assistant": _safe_text(answer[-CONTEXT_CHARS:])}
    return None


def contextual_transcript(transcript, messages):
    if not transcript.strip():
        return transcript
    return json.dumps({"previous_turn": last_spoken_pair(messages),
                       "current_utterance": _safe_text(transcript)},
                      ensure_ascii=False)
