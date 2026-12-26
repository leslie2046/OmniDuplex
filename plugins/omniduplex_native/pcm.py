"""Audio-only commit buffer using the framework reservation ownership helpers."""
import base64
from vllm_omni.engine.duplex.pcm_reservation import commit_ordered_reservation, rollback_ordered_reservation
from vllm_omni.engine.duplex.plugin import PcmAppendBuffer, PcmAppendReservation


class Reservation(PcmAppendReservation):
    def __init__(self, owner, operation_id, raw, payload):
        self._owner = owner
        self.operation_id = operation_id
        self._raw = raw
        self.payload = payload
        self._active = True

    @property
    def active(self):
        return self._active

    @property
    def byte_count(self):
        return len(self._raw)

    def commit(self):
        commit_ordered_reservation(self._owner.reservations, self, head_only=False)

    def rollback(self):
        restored = rollback_ordered_reservation(self._owner.reservations, self, self._owner.buffer, active_only=True)
        if any((r.payload or {}).get("is_speech") for r in restored):
            self._owner.had_speech = True


class CommitBuffer(PcmAppendBuffer):
    def __init__(self):
        self.buffer = bytearray()
        self.reservations = []
        self.had_speech = False

    @property
    def pending_byte_count(self):
        return len(self.buffer)

    def clear(self):
        self.buffer.clear()
        for reservation in self.reservations:
            reservation._active = False
        self.reservations.clear()
        self.had_speech = False

    def discard_uncommitted_prefix(self):
        """Drop only the pending unconfirmed PCM, never earlier reservations."""
        size = len(self.buffer)
        self.buffer.clear()
        self.had_speech = False
        return size

    def clear_force_listen(self):
        pass

    def has_pending(self):
        return bool(self.buffer)

    def has_reserved(self):
        return any(r.active for r in self.reservations)

    def prepare_append(self, payload, *, operation_id, chunk_period_ms, allow_emit):
        if payload.get("video_frames"):
            raise ValueError("Cascade accepts audio only")
        if not payload.get("audio"):
            return None
        if payload.get("format") != "pcm_f32le" or payload.get("sample_rate_hz") != 16000:
            raise ValueError("Cascade requires normalized 16 kHz float32 PCM")
        raw = base64.b64decode(payload["audio"], validate=True)
        if len(raw) % 4:
            raise ValueError("Incomplete PCM sample")
        self.buffer.extend(raw)
        self.had_speech |= bool(payload.get("is_speech", True))
        return None

    def prepare_commit(self, *, operation_id, chunk_period_ms):
        raw = bytes(self.buffer)
        payload = None
        if raw:
            payload = {"type": "audio", "audio": base64.b64encode(raw).decode("ascii"),
                       "format": "pcm_f32le", "sample_rate_hz": 16000,
                       "final": True, "is_speech": self.had_speech}
        self.buffer.clear()
        self.had_speech = False
        reservation = Reservation(self, operation_id, raw, payload)
        self.reservations.append(reservation)
        return reservation

    def flush(self, *, chunk_period_ms):
        reservation = self.prepare_commit(operation_id="flush", chunk_period_ms=chunk_period_ms)
        reservation.commit()
        return reservation.payload
