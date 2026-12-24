"""Server-owned admission limits for independent CPU API workers."""
import os
import re
from threading import Lock

DEFAULT_CAPACITY = 4
MAX_CAPACITY = 128


def validate_capacity(value):
    if type(value) is not int or not 1 <= value <= MAX_CAPACITY:
        raise ValueError("API worker capacity must be an integer from 1 to 128")
    return value


def capacity_from_env(name):
    value = os.environ.get(name, str(DEFAULT_CAPACITY))
    if not re.fullmatch(r"[0-9]{1,3}", value):
        raise ValueError("Invalid API worker capacity")
    from omniduplex_native.inference_capacity import api_override
    return validate_capacity(api_override(name, validate_capacity(int(value))))


class Admission:
    """Non-queuing capacity accounting, owned by one worker event loop."""
    def __init__(self, limit):
        self._lock = Lock()
        self.limit = validate_capacity(limit)
        self.active = 0
        self.accepted = 0
        self.rejected = 0
        self.released = 0

    def try_acquire(self):
        with self._lock:
            if self.active >= self.limit:
                self.rejected += 1
                return False
            self.active += 1
            self.accepted += 1
            return True

    def release(self):
        with self._lock:
            if self.active <= 0:
                raise RuntimeError("Unbalanced worker admission")
            self.active -= 1
            self.released += 1

    def snapshot(self):
        with self._lock:
            return {
                "limit": self.limit, "active": self.active,
                "available": self.limit - self.active,
                "accepted": self.accepted, "rejected": self.rejected,
                "released": self.released,
                "saturated": self.active == self.limit,
            }
