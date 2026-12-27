"""V05: same-socket natural voice turns and public playback-drain receipts.

No physical speaker or private history is observed. Keep one bounded synthetic
sink, withholding its cumulative acknowledgement until generation has ended.
"""
from __future__ import annotations

import asyncio

try:
    from . import realtime_acceptance_voice as voice
except ImportError:
    import realtime_acceptance_voice as voice


def forbidden_after_terminal(e):
    kind = e["type"]
    return (not voice.no_tool(e) or kind.startswith(("response.", "conversation.item.", "input_audio_buffer."))
            or kind in ("output_audio_buffer.cleared", "session.created", "session.updated", "session.resumed"))


def confirm_receipt(e, *, session_id, item_id, expected, require):
    """Pinned Native PlaybackAcknowledged.details, not a guessed flat schema.

    Pinned playback_ledger.py validates item_<response_id> on request; its
    public receipt contains an item ID but no explicit response ID.
    """
    details = voice.obj(e.get("event"))
    playback = voice.obj(details.get("playback"))
    require(e.get("type") == "playback.acknowledged"
            and details.get("type") == "playback.acknowledged"
            and details.get("session_id") == session_id
            and details.get("item_id") == item_id
            and type(details.get("epoch")) is int and details["epoch"] >= 0
            and details.get("truncate") is False
            and type(details.get("history_committed")) is bool,
            "playback_receipt_identity")
    require(all(type(v.get(k)) is int and v[k] == expected
                for v, keys in ((details, ("played_ms", "committed_ms")),
                                (playback, ("sent_ms", "played_ms", "committed_ms")))
                for k in keys)
            and type(playback.get("generated_ms")) is int
            and playback["generated_ms"] >= expected,
            "playback_receipt_cursor")


class DeferredSink:
    """Delegate the existing voice parser and withhold only its playback ACKs."""
    def __init__(self, session, require, prior=None):
        self.session, self.require, self.prior = session, require, prior
        self.pending = None
        self.chunks = 0
        self.receipt = False
        self.expected = None

    def __getattr__(self, name):
        return getattr(self.session, name)

    @property
    def phase(self):
        return self.session.phase

    @phase.setter
    def phase(self, value):
        self.session.phase = value

    async def send(self, kind, **fields):
        if kind != "playback.ack":
            return await self.session.send(kind, **fields)
        rid, iid = fields.get("response_id"), fields.get("item_id")
        played, committed = fields.get("played_ms"), fields.get("committed_ms")
        self.require(voice.ident(rid) and iid == "item_" + rid
                     and type(played) is int and type(committed) is int
                     and played == committed and played >= 0,
                     "invalid_playback_sink_cursor")
        if self.prior is not None:
            self.require(rid != self.prior["response_id"] and iid != self.prior["item_id"],
                         "playback_old_identity_reused")
        if self.pending is not None:
            self.require(rid == self.pending["response_id"] and iid == self.pending["item_id"]
                         and committed >= self.pending["committed_ms"],
                         "playback_sink_cursor_regressed")
        self.pending = fields
        self.chunks += 1

    async def receive(self, **kwargs):
        e = await self.session.receive(**kwargs)
        self.require(e["type"] != "playback.acknowledged", "unexpected_playback_receipt")
        if self.prior is not None:
            rid = voice.response_id(e, self.require)
            iid = e.get("item_id") or voice.obj(e.get("item")).get("id")
            self.require(rid != self.prior["response_id"] and iid != self.prior["item_id"],
                         "late_previous_playback_event")
        return e

    async def drain(self, record):
        self.require(self.pending is not None and self.chunks > 0, "playback_pcm_missing")
        sent = record.get("output_pcm_bytes")
        self.require(type(sent) is int and sent > 0 and sent % 2 == 0, "playback_invalid_pcm_count")
        expected = sent * 500 // voice.OUTPUT_RATE
        self.expected = expected
        self.require(expected > 0, "playback_cursor_below_one_ms", blocked=True)
        self.require(self.pending["played_ms"] == expected and self.pending["committed_ms"] == expected,
                     "playback_sink_cursor_mismatch")
        self.session.phase = "playback_drain"
        # audio_turn returned only after normal terminal and its quiet tail,
        # with no preceding ACK ever put on the wire by this sink.
        await self.session.send("playback.ack", **self.pending)
        # Runner owns the overall per-case timeout. Do not retry.
        while True:
            e = await self.session.receive()
            if e["type"] == "playback.acknowledged":
                confirm_receipt(e, session_id=self.session.session_id,
                                item_id=self.pending["item_id"], expected=expected,
                                require=self.require)
                self.receipt = True
                break
            self.require(not forbidden_after_terminal(e), "playback_generation_after_terminal")
        # A duplicate receipt, stale audio or another response cannot be
        # considered successful merely because the first ACK matched.
        try:
            async with asyncio.timeout(.25):
                while True:
                    e = await self.receive()
                    self.require(not forbidden_after_terminal(e), "playback_late_event")
        except TimeoutError:
            pass
        return expected


async def voice_playback_continuation(runner, ev, require):
    fixture = getattr(runner, "voice_fixture", None)
    key = runner.voice_keys.get("batch") or runner.voice_keys.get("voice")
    require(fixture is not None, "voice_fixture_required", blocked=True)
    require(bool(key), "local_playback_key_required", blocked=True)
    async with runner.session(ev, key=key, session_config=voice.session_config(),
                              expected_modalities=["audio"]) as s:
        voice.validate_ready(s.session_readback, require)
        require(s.session_readback.get("playback_commit_policy") == "ack_only"
                and s.session_readback.get("overlap_policy") == "listen_only",
                "playback_policy_unconfirmed", blocked=True)
        prior = None
        for idx in (1, 2):
            prefix = f"playback_turn_{idx}"
            sink = DeferredSink(s, require, prior=prior)
            count = len(ev.turns)
            try:
                await voice.audio_turn(sink, fixture, require, mode="batch", prefix=prefix)
                require(len(ev.turns) == count + 1, "playback_response_count")
                expected = await sink.drain(ev.turns[-1])
                prior = sink.pending
            finally:
                ev.checks[prefix + "_expected_cursor_ms"] = sink.expected
                ev.checks[prefix + "_receipt_confirmed"] = sink.receipt
                ev.checks[prefix + "_pcm_chunks"] = sink.chunks
            s.phase = "ready"
        ev.checks["playback_two_turns_same_socket"] = True
        ev.checks["physical_playback_observed"] = False
