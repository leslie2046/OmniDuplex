"""Mailbox-local immediate interruption threshold from genuine Silero frame scores."""
from dataclasses import dataclass

# Silero scores 512 samples at 16kHz: exactly 32ms per complete frame.
FRAMES = 10


@dataclass
class BargeGate:
    run: int = 0
    owner: object = None
    saw_overlap: bool = False
    overlap_owner: object = None
    prefix_only: bool = False

    def reset(self):
        self.run = 0
        self.owner = None
        self.saw_overlap = False
        self.overlap_owner = None
        self.prefix_only = False

    def observe(self, scores, owner):
        """No score for a partial frame; low probability breaks continuity.

        A run that starts without an old reply or spans a reply/epoch change
        must not be used to cancel a new reply.
        """
        qualified = False
        for high in scores:
            if not high:
                self.run = 0
                self.owner = None
                continue
            if self.run == 0:
                self.owner = owner
            self.run = min(FRAMES, self.run + 1)
            if self.run >= FRAMES and owner is not None and owner == self.owner:
                qualified = True
        return qualified
