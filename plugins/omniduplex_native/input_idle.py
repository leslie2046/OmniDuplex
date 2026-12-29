"""Server-owned input inactivity deadline, independent of control traffic."""
import math
import os
from dataclasses import dataclass, field
from collections.abc import Mapping
from collections import deque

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
    ack_only: bool = False
    playback: set = field(default_factory=set)
    cleared: deque = field(default_factory=lambda: deque(maxlen=64))

    def touch(self, now):
        self.last_input = now

    def remaining(self, now):
        if self.timeout == 0:
            return None
        deadline = self.last_input + self.timeout
        # Generation and confirmed outstanding playback share the same bounded grace.
        if (self.active or self.playback) and now >= deadline:
            deadline += 120.0
            return min(1.0, max(0.0, deadline - now))
        return max(0.0, deadline - now)

    def response(self, event_type, response_id):
        if event_type == "response.created" and response_id:
            self.active.add(response_id)
        elif event_type == "response.done" and response_id:
            self.active.discard(response_id)

    def _playback(self, response_id, snapshot):
        if (not self.ack_only or not isinstance(response_id, str) or not response_id
                or response_id in self.cleared or not isinstance(snapshot, Mapping)):
            return
        sent, committed = snapshot.get("sent_ms"), snapshot.get("committed_ms")
        # Native ledger cursors (not browser claims, PCM estimates or ACK arrival time).
        if type(sent) not in (int, float) or type(committed) not in (int, float):
            return
        if not (math.isfinite(sent) and math.isfinite(committed) and sent >= 0 and committed >= 0):
            return
        if sent > committed:
            self.playback.add(response_id)
        else:
            self.playback.discard(response_id)

    def observe(self, event):
        kind = event.type
        if kind in ("session.created", "session.updated"):
            policy = event.session.get("playback_commit_policy")
            if isinstance(policy, str):
                self.ack_only = policy == "ack_only"
                if not self.ack_only:
                    self.playback.clear()
        elif kind in ("response.created", "response.done"):
            response = event.response
            response_id = response.get("id")
            if kind == "response.done":
                metadata = response.get("metadata")
                if isinstance(metadata, Mapping):
                    self._playback(response_id, metadata.get("playback"))
            self.response(kind, response_id)
        elif kind == "response.output_audio.delta":
            metadata = event.metadata
            if isinstance(metadata, Mapping):
                self._playback(event.response_id, metadata.get("playback"))
        elif kind == "playback.acknowledged":
            # ACK ledger validates item_<response_id> before emitting this event.
            # Ignore foreign/late acknowledgements and never refresh last_input.
            details = event.details
            item_id = details.get("item_id")
            if isinstance(item_id, str) and item_id.startswith("item_"):
                response_id = item_id.removeprefix("item_")
                if response_id in self.active or response_id in self.playback:
                    self._playback(response_id, details.get("playback"))
        elif kind == "output_audio_buffer.cleared":
            response_id = event.response_id
            if isinstance(response_id, str) and response_id:
                self.playback.discard(response_id)
                self.cleared.append(response_id)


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
