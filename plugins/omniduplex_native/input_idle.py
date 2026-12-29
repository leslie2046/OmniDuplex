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

PROTECTION_SECONDS = 120.0


def _epoch(metadata):
    if not isinstance(metadata, Mapping):
        return None
    epoch = metadata.get("epoch")
    if epoch is None and isinstance(metadata.get("duplex_event"), Mapping):
        epoch = metadata["duplex_event"].get("epoch")
    return epoch if type(epoch) is int and epoch >= 0 else None


def _cursor(snapshot):
    if not isinstance(snapshot, Mapping):
        return None
    sent, played, committed = (snapshot.get(key) for key in ("sent_ms", "played_ms", "committed_ms"))
    # Native playback cursors are nonnegative integral milliseconds. The
    # upstream ACK ledger does not clamp reported playback to sent audio.
    if not all(type(value) is int and value >= 0 for value in (sent, played, committed)):
        return None
    if not committed <= played <= sent:
        return None
    return sent, played, committed


@dataclass
class PlaybackWatch:
    epoch: int
    sent: int
    played: int
    committed: int
    pending_since: float | None
    last_progress: float | None = None
    acked_played: int = 0
    terminal_completed: bool = False

    def deadline(self, input_deadline, *, generating):
        if self.sent <= self.acked_played and not generating:
            return input_deadline
        if self.last_progress is not None:
            # Catching up with the currently sent chunk while generation is
            # still active is not a final playback ACK. Real progress still
            # protects this same response across its next audio packet.
            return max(input_deadline, self.last_progress + PROTECTION_SECONDS)
        if self.sent <= self.acked_played:
            return input_deadline
        # Only a validated advancing ACK can break the original absolute
        # grace. New output, repeated ACKs and zero-played snapshots cannot.
        if self.pending_since is None:
            return input_deadline
        return max(input_deadline, min(input_deadline + PROTECTION_SECONDS,
                                       self.pending_since + PROTECTION_SECONDS))


@dataclass
class InputIdle:
    timeout: float
    last_input: float
    active: dict[str, int | None] = field(default_factory=dict)
    ack_only: bool = False
    playback: dict[str, PlaybackWatch] = field(default_factory=dict)
    cleared: deque = field(default_factory=lambda: deque(maxlen=64))
    epoch: int | None = None
    last_playback_end: float | None = None

    def touch(self, now):
        self.last_input = now

    def remaining(self, now):
        if self.timeout == 0:
            return None
        input_deadline = self.last_input + self.timeout
        idle_deadline = max(input_deadline, self.last_playback_end + self.timeout
                            if self.last_playback_end is not None else input_deadline)
        if now < idle_deadline:
            return idle_deadline - now
        # Completion of an independent response does not expand another
        # response's generation/no-progress budget.
        deadline = max(idle_deadline, input_deadline + PROTECTION_SECONDS if self.active else input_deadline)
        for rid, watch in self.playback.items():
            deadline = max(deadline, watch.deadline(input_deadline, generating=rid in self.active))
        # Recheck changing server-side generation/playback state promptly.
        remaining = max(0.0, deadline - now)
        return min(1.0, remaining) if deadline > idle_deadline else remaining

    def _advance_epoch(self, epoch):
        if epoch is None:
            return True
        if self.epoch is not None and epoch < self.epoch:
            return False
        if self.epoch is not None and epoch > self.epoch:
            # Epoch advances invalidate prior-generation output; a late ACK
            # for an old response may not resurrect its idle protection.
            old = {rid for rid, generation in self.active.items() if generation != epoch}
            old.update(rid for rid, watch in self.playback.items() if watch.epoch != epoch)
            for rid in old:
                self.active.pop(rid, None)
                self.playback.pop(rid, None)
                self.cleared.append(rid)
        self.epoch = epoch
        return True

    def response(self, event_type, response_id, epoch=None, *, now=None, completed=False):
        if not isinstance(response_id, str) or not response_id or not self._advance_epoch(epoch):
            return
        if event_type == "response.created" and response_id not in self.cleared:
            self.active.setdefault(response_id, epoch)
        elif event_type == "response.done":
            watch = self.playback.get(response_id)
            if response_id in self.active and watch is not None:
                watch.terminal_completed = completed
                if watch.acked_played >= watch.sent:
                    self._finish_playback(response_id, watch, now)
            self.active.pop(response_id, None)

    def _finish_playback(self, response_id, watch, now, *, alive=None):
        # Only a naturally completed response and its validated full ACK
        # establish a new idle origin, at the later of the two observations.
        # Never let a late ACK or terminal resurrect an expired session.
        if (watch.terminal_completed and watch.sent > 0 and now is not None
                and watch.last_progress is not None
                and now < watch.last_progress + PROTECTION_SECONDS
                and (self.remaining(now) != 0 if alive is None else alive)):
            self.last_playback_end = (now if self.last_playback_end is None
                                      else max(self.last_playback_end, now))
        self.playback.pop(response_id, None)
        if response_id not in self.cleared:
            self.cleared.append(response_id)

    def _clear(self, response_id):
        if isinstance(response_id, str) and (response_id in self.active or response_id in self.playback):
            self.playback.pop(response_id, None)
            if response_id not in self.cleared:
                self.cleared.append(response_id)

    def _sent_snapshot(self, response_id, metadata, now):
        if (not self.ack_only or not isinstance(response_id, str) or not response_id
                or response_id in self.cleared or not isinstance(metadata, Mapping)):
            return
        if response_id not in self.active and response_id not in self.playback:
            return
        epoch = _epoch(metadata)
        cursor = _cursor(metadata.get("playback"))
        if epoch is None or cursor is None:
            return
        watch = self.playback.get(response_id)
        expected = self.active.get(response_id)
        if (expected is not None and expected != epoch) or (watch is not None and watch.epoch != epoch):
            return
        if not self._advance_epoch(epoch) or (response_id not in self.active and response_id not in self.playback):
            return
        sent, played, committed = cursor
        if watch is None:
            if not sent:
                return
            watch = PlaybackWatch(epoch, sent, played, committed, now if sent else None)
            self.playback[response_id] = watch
            if response_id in self.active:
                self.active[response_id] = epoch
            return
        if sent < watch.sent or played < watch.played or committed < watch.committed:
            return
        watch.sent, watch.played, watch.committed = cursor
        if watch.pending_since is None and sent > watch.acked_played:
            watch.pending_since = now
        # Output/terminal snapshots reflect ledger state, never renew progress
        # or restart the initial no-ACK window even across PCM chunks.

    def _ack(self, details, now):
        if not self.ack_only or not isinstance(details, Mapping):
            return
        item_id = details.get("item_id")
        if not isinstance(item_id, str) or not item_id.startswith("item_"):
            return
        response_id = item_id.removeprefix("item_")
        watch = self.playback.get(response_id)
        epoch = _epoch(details)
        if (watch is None or response_id in self.cleared or epoch is None
                or epoch != watch.epoch or epoch != self.epoch):
            return
        cursor = _cursor(details.get("playback"))
        if cursor is None:
            return
        sent, played, committed = cursor
        raw_played, raw_committed = details.get("played_ms"), details.get("committed_ms")
        if (not all(type(value) is int and value >= 0 for value in (raw_played, raw_committed))
                or not raw_committed <= raw_played <= sent <= watch.sent):
            return
        if details.get("truncate") is True:
            # A validated, explicit hard truncation stops this response's
            # playback; it cannot be used to renew the deadline.
            self._clear(response_id)
            return
        # Native reports the original client cursor alongside its resulting
        # ledger. Reject a clamped, regressing, oversized or duplicate report.
        if (raw_played != played or raw_committed != committed
                or played < watch.played or committed < watch.committed):
            return
        alive_before_ack = self.remaining(now) != 0
        progress_origin = watch.last_progress if watch.last_progress is not None else watch.pending_since
        # An independent response or later input can keep this session
        # alive, but cannot revive an expired playback owner's protection.
        if (not alive_before_ack or (progress_origin is not None
                and now >= progress_origin + PROTECTION_SECONDS)):
            if played >= watch.sent:
                self._clear(response_id)
            return
        if played > watch.acked_played:
            # A ledger snapshot may precede the ACK event. Credit each actual
            # advancing ACK exactly once, including a fully played chunk
            # while that same response is still generating further audio.
            watch.last_progress = now
            watch.acked_played = played
        # A final ACK removes playback protection; a new audio chunk while
        # generation is active may still need the last real progress time.
        watch.played, watch.committed = played, committed
        if played >= watch.sent:
            watch.pending_since = None
            if response_id not in self.active:
                self._finish_playback(response_id, watch, now, alive=alive_before_ack)

    def observe(self, event, now):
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
            if not isinstance(response_id, str) or not response_id:
                return
            metadata = response.get("metadata")
            epoch = _epoch(metadata)
            if kind == "response.done":
                if response.get("status") == "cancelled":
                    if epoch is None or self.epoch is None or epoch >= self.epoch:
                        self._clear(response_id)
                elif response_id in self.active:
                    self._sent_snapshot(response_id, metadata, now)
            self.response(kind, response_id, epoch, now=now, completed=response.get("status") == "completed")
        elif kind == "response.output_audio.delta":
            if isinstance(event.response_id, str) and event.response_id in self.active:
                self._sent_snapshot(event.response_id, event.metadata, now)
        elif kind == "playback.acknowledged":
            self._ack(event.details, now)
        elif kind == "output_audio_buffer.cleared":
            self._clear(event.response_id)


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
