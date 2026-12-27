"""Server-owned input inactivity deadline, independent of control traffic."""
import math
import os
from dataclasses import dataclass, field

def timeout_from_env():
    value = float(os.environ.get("OMNI_AUDIO_IDLE_TIMEOUT_S", "60"))
    if not math.isfinite(value) or value < 0:
        raise ValueError("OMNI_AUDIO_IDLE_TIMEOUT_S must be finite and nonnegative")
    return value

@dataclass
class InputIdle:
    timeout: float
    last_input: float
    active: set = field(default_factory=set)

    def touch(self, now):
        self.last_input = now

    def remaining(self, now):
        if self.timeout == 0:
            return None
        deadline = self.last_input + self.timeout
        # A live response may finish, but cannot hold a slot forever.
        if self.active and now >= deadline:
            deadline += 120.0
            return min(1.0, max(0.0, deadline - now))
        return max(0.0, deadline - now)

    def response(self, event_type, response_id):
        if event_type == "response.created" and response_id:
            self.active.add(response_id)
        elif event_type == "response.done" and response_id:
            self.active.discard(response_id)

def is_input(command):
    from vllm_omni.engine.duplex.commands import AppendAudio, AppendText, CreateItem, SignalTurn
    if isinstance(command, SignalTurn) and command.event == "omniduplex.speech":
        text = command.signal_payload.get("text")
        return isinstance(text, str) and bool(text.strip())
    if isinstance(command, AppendAudio):
        return bool(command.audio)
    if isinstance(command, AppendText):
        return bool(command.text.strip())
    if isinstance(command, CreateItem):
        item = command.item
        return item.get("role") == "user" and any(
            isinstance(part, dict) and part.get("type") in {"input_text", "text"}
            and isinstance(part.get("text"), str) and bool(part["text"].strip())
            for part in (item.get("content") or [])
        )
    return False
