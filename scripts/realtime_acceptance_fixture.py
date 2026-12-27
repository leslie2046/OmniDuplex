"""Explicit staging-only V04 fixture orchestration and observed PCM proof.

The public OD-v2 session readback intentionally does not expose Provider routes.
A dedicated App/route is confirmed by the operator once. This is NOT verified
from the opaque App key before the first generation; receipt of authenticated,
run-specific synthetic PCM then establishes actual fixture use before audio
input is sent. A missing/mismatched proof blocks, not passes or retries.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import dataclass, field
import secrets
import re
import struct

try:
    from .realtime_paced_tts_fixture import (
        PacedTTSFixture, STAGING_MODEL, STAGING_DURATION_MS, STAGING_TTL_SECONDS,
        STAGING_TOKEN_PATTERN,
    )
except ImportError:  # Direct command-line runner.
    from realtime_paced_tts_fixture import (
        PacedTTSFixture, STAGING_MODEL, STAGING_DURATION_MS, STAGING_TTL_SECONDS,
        STAGING_TOKEN_PATTERN,
    )

DEFAULT_FIXTURE_PORT = 18199
LABELS = ("positive_old", "positive_new", "negative_old")
MAX_OBSERVED_BYTES = 24000 * 2 * 15


@dataclass(frozen=True)
class FixtureConfig:
    api_key: str = field(repr=False)
    token: str = field(repr=False)
    port: int


def preflight(*, mode, confirmed, api_key, reserved_keys, token,
              port=DEFAULT_FIXTURE_PORT, require):
    """Local validation only; no socket, network request or key disclosure."""
    require(mode == "staging" and (confirmed is True or confirmed == "1"
                                    or (type(confirmed) is int and confirmed == 1)),
            "v04_fixture_route_unconfirmed", blocked=True)
    require(isinstance(api_key, str) and re.fullmatch(r"od_sk_[A-Za-z0-9_-]{4,512}", api_key) is not None
            and api_key not in set(k for k in reserved_keys if k),
            "v04_dedicated_fixture_app_key_required", blocked=True)
    require(isinstance(token, str) and STAGING_TOKEN_PATTERN.fullmatch(token) is not None,
            "v04_fixture_token_required", blocked=True)
    if isinstance(port, str) and port.isascii() and port.isdecimal() and len(port) <= 5:
        port = int(port)
    require(type(port) is int and 1024 <= port <= 65535,
            "v04_fixture_port_invalid", blocked=True)
    return FixtureConfig(api_key, token, port)


@dataclass
class Observation:
    record: object = field(repr=False)
    frame: bytes = field(repr=False)
    size: int = 0
    status: str | None = None


class FixtureProof:
    """Own one explicitly configured localhost-only fixture and its proof.

    Caller must scope this context to V04 only and check assert_complete()
    after context cleanup. No real Provider calls originate from this helper.
    """

    def __init__(self, config, require, *, ttl=STAGING_TTL_SECONDS):
        if type(ttl) not in (int, float) or not 0 < ttl <= STAGING_TTL_SECONDS:
            raise ValueError("Invalid fixture proof lifetime")
        self.require = require
        self.ttl = ttl
        self.fixture = PacedTTSFixture(duration_ms=STAGING_DURATION_MS, model=STAGING_MODEL,
                                      staging_token=config.token, port=config.port,
                                      proof_nonce=secrets.token_bytes(32))
        self.observations = {}
        self.expired = False
        self.closed = False
        self._expiry = None

    async def __aenter__(self):
        try:
            await self.fixture.__aenter__()
        except OSError:
            self.require(False, "v04_fixture_bind_failed", blocked=True)
        self._expiry = asyncio.create_task(self._expire())
        return self

    async def _expire(self):
        await asyncio.sleep(self.ttl)
        self.expired = True
        self.fixture.server.close()

    async def __aexit__(self, exc_type, exc, tb):
        if self._expiry is not None:
            self._expiry.cancel()
            await asyncio.gather(self._expiry, return_exceptions=True)
            self._expiry = None
        await self.fixture.__aexit__(exc_type, exc, tb)
        self.closed = True

    def observe(self, label, event):
        """Match the actual client PCM stream before its next generation/input.

        No assumption about PCM packet boundaries. Native API TTS converts
        int16 to float32 and back to int16, so permit only one quantization LSB
        per sample; a nonmatching stream must block before the ASR fixture gate.
        """
        if event.get("type") != "response.output_audio.delta":
            return
        req = self.require
        req(not self.expired and not self.closed and label in LABELS,
            "v04_fixture_proof_unavailable", blocked=True)
        raw = event.get("delta")
        req(isinstance(raw, str) and 0 < len(raw) <= ((MAX_OBSERVED_BYTES + 2) // 3 * 4),
            "v04_fixture_pcm_invalid", blocked=True)
        try:
            pcm = base64.b64decode(raw, validate=True)
        except (ValueError, binascii.Error):
            req(False, "v04_fixture_pcm_invalid", blocked=True)
        req(len(pcm) >= 2 and len(pcm) % 2 == 0, "v04_fixture_pcm_invalid", blocked=True)
        observed = self.observations.get(label)
        if observed is None:
            index = LABELS.index(label)
            req(tuple(self.observations) == LABELS[:index]
                and all(item.status is not None for item in self.observations.values())
                and len(self.fixture.utterances) == index + 1,
                "v04_fixture_utterance_unobserved", blocked=True)
            record = self.fixture.utterances[index]
            frame = record.proof_frame
            req(isinstance(frame, bytes) and len(frame) >= 128 and record.chunks > 0,
                "v04_fixture_utterance_unobserved", blocked=True)
            observed = Observation(record, frame)
            self.observations[label] = observed
        req(observed.status is None and observed.size + len(pcm) <= MAX_OBSERVED_BYTES
            and observed.size + len(pcm) <= observed.record.chunks * len(observed.frame),
            "v04_fixture_pcm_budget_or_terminal", blocked=True)
        # Cycle the exact expected frame at the observed PCM byte position.
        # Fast byte-equality path; only compute per-sample tolerance if necessary.
        offset = observed.size % len(observed.frame)
        count = len(pcm)
        expected = (observed.frame * ((offset + count + len(observed.frame) - 1)
                                      // len(observed.frame)))[offset:offset+count]
        if pcm != expected:
            req(all(abs(actual - intended) <= 1
                    for (actual,), (intended,) in zip(struct.iter_unpack("<h", pcm),
                                                       struct.iter_unpack("<h", expected), strict=True)),
                "v04_fixture_pcm_mismatch", blocked=True)
        observed.size += count

    def proven(self, label):
        # Require at least 64 unique samples of the run-specific signature,
        # never admit a first tiny packet as sufficient proof.
        observed = self.observations.get(label)
        return observed is not None and observed.size >= 128

    def finish(self, label, status, audio_bytes):
        req = self.require
        observation = self.observations.get(label)
        expected = "cancelled" if label == "positive_old" else "completed"
        req(self.proven(label) and observation.status is None and status == expected
            and observation.size == audio_bytes, "v04_fixture_response_proof_incomplete", blocked=True)
        if status == "completed":
            req(observation.size == self.fixture.duration_ms * 48,
                "v04_fixture_pcm_incomplete", blocked=True)
        observation.status = status

    def assert_complete(self):
        """After cleanup only: permit PASS only for three uniquely proven streams."""
        req = self.require
        summary = self.fixture.summary()
        req(self.closed and not self.expired and tuple(self.observations) == LABELS
            and summary["accepted_utterances"] == 3 and summary["completed_utterances"] == 2
            and summary["cancelled_utterances"] == 1 and summary["active_connections"] == 0
            and summary["rejected"] == 0,
            "v04_fixture_evidence_incomplete", blocked=True)
        for label, observation in self.observations.items():
            completed = label != "positive_old"
            req(self.proven(label) and observation.status == ("completed" if completed else "cancelled")
                and observation.record.completed is completed
                and observation.record.cancelled is (not completed),
                "v04_fixture_terminal_mismatch", blocked=True)

    def summary(self):
        """Only aggregate counters and fixed test-label proof, never PCM or IDs."""
        return {**self.fixture.summary(), "closed": self.closed, "expired": self.expired,
                "route_asserted_by_operator": True,
                "pcm_proof": {label: {"matched_pcm_bytes": observation.size,
                                      "matched": self.proven(label),
                                      "status": observation.status}
                              for label, observation in self.observations.items()}}
