"""Per-session streaming ASR ownership on the *accepted* Head PCM buffer.

The ordinary commit buffer remains the byte accounting authority. No provider
I/O is awaited by the append path. A reservation's exact bytes and input ID
must match the actual submitted unit; unexpected merge, rollback, replacement
or cancellation never causes replay or a second (batch) provider request.
"""
import asyncio
import base64
import hashlib
import logging
from collections import OrderedDict
from dataclasses import dataclass
from time import perf_counter
from uuid import uuid4

from .api_asr_worker import EmptyASRTranscript, ManagedASRRequestFailure, close_realtime_asr
from .asr_stream_binding import streaming_route
from .api_asr_preconnect import schedule as schedule_preconnect
from .pcm import CommitBuffer, Reservation
from .asr_partial_event import project_partial

# At most 300 ms of previously dropped VAD pre-onset PCM. It is charged to
# the normal upstream input-byte ledger only when prepended to an admitted
# speech append. No provider task exists while the detector is pending.
MAX_PREFIX = 16 * 4 * 300
# Deferred user commits can legitimately coexist (listen-only). Bound all
# per-session remote jobs, including completed-but-not-consumed results.
MAX_RETAINED = 8
MAX_PENDING_SCOPE_CLOSES = 16
MAX_TEXT = 16384
logger = logging.getLogger(__name__)


@dataclass
class _Turn:
    item: str
    route_json: str
    scope: str | None = None
    stream: object = None
    sent: int = 0
    digest: object = None
    failed: bool = False
    result: asyncio.Task | None = None
    started: float = 0.0
    last_partial_at: float = -1.0
    early_revision: int = 0
    loop: object = None
    last_segment_sent: int = 0
    silent_frames: int = 0
    first_partial_at: float | None = None
    committed_at: float | None = None
    finished_at: float | None = None
    reported: bool = False


class _ManagedReservation(Reservation):
    def commit(self):
        active = self.active
        super().commit()
        if active:
            self._owner._settle_reservation(self, commit=True)

    def rollback(self):
        active = self.active
        super().rollback()
        if active:
            # Rollback can restore this and every later reservation.
            self._owner._settle_reservation(self, commit=False)


class ManagedCommitBuffer(CommitBuffer):
    def __init__(self, *, stream_factory=None, scope_closer=None):
        super().__init__()
        self._factory = stream_factory
        self._scope_closer = scope_closer or close_realtime_asr
        # Private scope belongs only to this real session buffer. At most
        # one candidate is idle/reusable; overlapping unadopted turns get
        # independent IDs so later discards cannot cancel newer speech.
        self._scope_items = {}
        self._adoptable = set()
        self._idle_scope = None
        self._latest_scope = None
        self._scope_closes = {}
        self._preconnect_route = None
        self._preconnect_task = None
        self._pool_closed = False
        self._live = None
        self._reserved = OrderedDict()
        self._committed = OrderedDict()
        self._inflight = {}
        self._partials = OrderedDict()
        self._prefix = b""
        self._poisoned = False
        self._runner = None
        self.managed_generation = 0

    def _retire_scope(self, scope):
        if scope is None:
            return
        if self._preconnect_task is not None and self._preconnect_task[0] == scope:
            task=self._preconnect_task[1]
            self._preconnect_task=None
            if not task.done():task.cancel()
        if self._idle_scope is not None and self._idle_scope[0] == scope:
            self._idle_scope = None
        if scope in self._scope_closes or len(self._scope_closes) >= MAX_PENDING_SCOPE_CLOSES:
            # This scope has already been detached from reuse. The Worker idle
            # sweep is the fallback if a bounded cleanup task cannot be queued.
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._scope_closer(scope))
        self._scope_closes[scope] = task

        def settled(done):
            if self._scope_closes.get(scope) is done:
                self._scope_closes.pop(scope, None)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(settled)

    def schedule_preconnect(self, runner):
        # After actual runtime update and its input-generation invalidation.
        # A voice detector is configured; text-only/manual configurations
        # without confirmed speech detection retain the normal onset path.
        route_json = self.active_route(runner)
        if (route_json is None or route_json==self._preconnect_route or self._pool_closed
                or self._idle_scope is not None or self._live is not None or self._scope_items
                or getattr(runner.control,"_config",None) is None or self._poisoned):
            return
        scope = "asr_"+uuid4().hex
        task = schedule_preconnect(scope,streaming_route(route_json))
        if task is not None:
            self._preconnect_route=route_json
            self._preconnect_task=(scope,task)
            self._idle_scope=(scope,route_json)

    def _scope_for_turn(self, item, route_json):
        idle, self._idle_scope = self._idle_scope, None
        if idle is not None and idle[1] == route_json:
            scope = idle[0]
        else:
            if idle is not None:
                self._retire_scope(idle[0])
            scope = "asr_" + uuid4().hex
        self._latest_scope = scope
        self._scope_items[item] = (scope, route_json)
        return scope

    def _settle_scope(self, item, *, adopted=False, expected=None):
        if expected is not None and self._scope_items.get(item, (None,))[0] != expected:
            return
        self._adoptable.discard(item)
        owned = self._scope_items.pop(item, None)
        if owned is None:
            return
        scope, _ = owned
        if adopted and scope == self._latest_scope and not self._pool_closed:
            if self._idle_scope is not None and self._idle_scope[0] != scope:
                self._retire_scope(self._idle_scope[0])
            self._idle_scope = owned
        else:
            self._retire_scope(scope)

    async def shutdown_asr_pool(self):
        """Real Realtime teardown (including runtime failure/expire/shutdown)."""
        self._pool_closed = True
        self.invalidate_streams()
        tasks = tuple(self._scope_closes.values())
        if tasks:
            try:
                async with asyncio.timeout(1):
                    await asyncio.gather(*tasks, return_exceptions=True)
            except TimeoutError:
                pass

    @staticmethod
    def active_route(runner):
        from .api_asr_routes import ASR_INFO
        value = runner.session.runtime_config.get(ASR_INFO)
        return value if streaming_route(value) is not None else None

    def note_dropped_prefix(self, runner, payload, vad):
        if self.active_route(runner) is None or vad is None or self.buffer or self._live is not None:
            return
        # Only inactive pre-onset samples. Never collect part of a retired turn.
        if vad.speech_started or vad.speech_active or vad.should_commit or self._poisoned:
            self._prefix = b""
            return
        try:
            raw = base64.b64decode(payload.get("audio", ""), validate=True)
            if len(raw) % 4 or payload.get("format") != "pcm_f32le" or payload.get("sample_rate_hz") != 16000:
                return
            self._prefix = (self._prefix + raw)[-MAX_PREFIX:]
        except (ValueError, TypeError):
            self._prefix = b""

    def add_prefix(self, runner, payload, vad):
        if self.active_route(runner) is None:
            return payload
        if self._poisoned or self._live is not None:
            self._prefix = b""
            return payload
        # Confirmed onset only. Existing gated/accepted leading audio is
        # already in self.buffer and must not be duplicated.
        if vad is None or not vad.speech_started:
            if self.buffer:
                self._prefix = b""
            return payload
        raw_prefix, self._prefix = self._prefix, b""
        if self.buffer or not raw_prefix:
            return payload
        prefix_ms = MAX_PREFIX // 64
        detector = getattr(runner.control, "_detector", None)
        setting = getattr(getattr(detector, "config", None), "prefix_padding_ms", prefix_ms)
        if isinstance(setting, (int, float)):
            prefix_ms = max(0, min(prefix_ms, int(setting)))
        # Include the previously dropped confirmation frames even when
        # prefix_padding_ms=0: Silero confirms after several scored frames.
        prefix_bytes = min(MAX_PREFIX, (prefix_ms + 96) * 64)
        try:
            raw = base64.b64decode(payload["audio"], validate=True)
            if len(raw) % 4:
                return payload
            return {**payload, "audio": base64.b64encode(raw_prefix[-prefix_bytes:] + raw).decode("ascii")}
        except (KeyError, ValueError, TypeError):
            return payload

    def accepted(self, runner, projector, vad, payload):
        """Called only *after* Head admission and commit-buffer charging."""
        route_json = self.active_route(runner)
        if route_json is None or self._poisoned or self._pool_closed:
            return
        item = projector.active_input_item_id
        if not isinstance(item, str) or not 0 < len(item) <= 256:
            return
        self._runner = runner
        self._prefix = b""
        if self._live is None:
            # Do not open on silence/noise or the unconfirmed 320ms gate
            # prefix. Native clients without server VAD use their existing
            # authoritative input speech classification.
            onset = (vad.speech_started or vad.speech_active) if vad is not None else payload.get("is_speech") is True
            if not onset:
                return
            turn = _Turn(item=item, route_json=route_json, digest=hashlib.sha256(), started=perf_counter())
            self._live = turn
            turn.loop = asyncio.get_running_loop()
            try:
                if (len(self._reserved) + len(self._committed) + len(self._inflight) >= MAX_RETAINED
                        or len(self._scope_items) >= MAX_RETAINED or item in self._scope_items):
                    raise ManagedASRRequestFailure("Too many retained or ambiguous ASR turns")
                turn.scope = self._scope_for_turn(item, route_json)
                factory = self._factory
                if factory is None:
                    from .api_asr_worker import RemoteASRStream
                    factory = RemoteASRStream
                turn.stream = factory(streaming_route(route_json), on_partial=lambda text: self._dispatch_partial(turn, text),
                                      session_id=turn.scope)
            except Exception:
                turn.failed = True
                self._report(turn, "failed")
                if turn.scope is not None:
                    self._settle_scope(item)
        turn = self._live
        # A new projection item with uncommitted old bytes is an ambiguity,
        # not a request to relabel/replay them.
        if turn.item != item or turn.route_json != route_json or turn.sent > len(self.buffer):
            self._retire(turn)
            self._live = None
            self._poisoned = True
            return
        if turn.failed:
            return
        raw = bytes(self.buffer[turn.sent:])
        if raw:
            try:
                turn.stream.append(raw)
                turn.digest.update(raw)
                turn.sent += len(raw)
                self._maybe_segment(turn, vad)
            except Exception:
                turn.failed = True
                self._retire(turn)

    @staticmethod
    def _maybe_segment(turn, vad):
        # Reuse actual Silero evidence, not wall time or a second VAD.
        # A Smart Turn rejected pause can be a useful provider-only boundary.
        if vad is None or vad.should_commit or not vad.speech_active:
            turn.silent_frames = 0
            return
        for frame_speech in getattr(vad, "frame_speech", ()):
            turn.silent_frames = 0 if frame_speech else min(10, turn.silent_frames + 1)
        if turn.sent - turn.last_segment_sent >= 20 * 16000 * 4 and turn.silent_frames >= 10:
            segment = getattr(turn.stream, "segment", None)
            if segment is not None:
                segment()
                turn.last_segment_sent = turn.sent
                turn.silent_frames = 0

    def _dispatch_partial(self, turn, text):
        # Transport callbacks normally run on this loop. Never let another
        # thread mutate a live input owner; callbacks queued after retirement
        # are fenced again by _on_partial.
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        if current is turn.loop:
            self._on_partial(turn, text)
        elif not turn.loop.is_closed():
            try:
                turn.loop.call_soon_threadsafe(self._on_partial, turn, text)
            except RuntimeError:
                pass

    def early_live(self, item, token, route):
        turn = self._live
        return (turn is not None and not turn.failed and turn.item == item
                and id(turn) == token and turn.route_json == route)

    def _on_partial(self, turn, text):
        # The callback belongs to this exact live input and route. Once
        # commit starts, partials are no longer forwarded; only the final
        # confirmed native transcript may modify that item.
        runner = self._runner
        if (self._live is not turn or turn.failed or runner is None or runner.run.closing
                or self.active_route(runner) != turn.route_json
                or getattr(runner.out.projector, "active_input_item_id", None) != turn.item
                or not isinstance(text, str) or len(text) > MAX_TEXT):
            return
        now = perf_counter()
        if turn.first_partial_at is None and text.strip():
            turn.first_partial_at = now
        bridge = getattr(runner, "_semantic_interrupt", None)
        if bridge is not None:
            turn.early_revision += 1
            try:
                bridge.observe_early(turn.item, id(turn), turn.route_json, turn.early_revision, text)
            except Exception:
                logger.warning("early interruption evidence unavailable")
        if now - turn.last_partial_at < 0.1:
            return
        turn.last_partial_at = now
        revision = self._partials.get(turn.item, 0) + 1
        self._partials[turn.item] = revision
        self._emit_partial(turn.item, revision, text)

    def _emit_partial(self, item, revision, text, *, discarded=False):
        runner = self._runner
        if runner is None or runner.run.closing:
            return
        try:
            runner.emit({"type": "input.transcribing", "epoch": runner.session.epoch,
                         "realtime_item_id": item, "revision": revision,
                         "partial_transcript": text, "discarded": discarded})
        except Exception:
            # Projection/optional UI must not cause a turn or session failure.
            pass

    @staticmethod
    def _report(turn, outcome):
        if turn.reported:
            return
        turn.reported = True

        def elapsed(a, b):
            return round((b - a) * 1000) if a is not None and b is not None and b >= a else None

        # Local monotonic offsets only: no transcript, route, provider
        # message, request body, IDs or credentials enter operational logs.
        logger.info("streaming_asr_head outcome=%s onset_to_first_partial_ms=%s "
                    "onset_to_commit_ms=%s onset_to_final_ms=%s commit_to_final_ms=%s",
                    outcome, elapsed(turn.started, turn.first_partial_at),
                    elapsed(turn.started, turn.committed_at),
                    elapsed(turn.started, turn.finished_at),
                    elapsed(turn.committed_at, turn.finished_at))

    async def _finish(self, turn):
        try:
            text = await turn.stream.finish()
        except asyncio.CancelledError:
            self._report(turn, "cancelled")
            self._settle_scope(turn.item, expected=turn.scope)
            raise
        except Exception:
            self._report(turn, "failed")
            self._settle_scope(turn.item, expected=turn.scope)
            raise
        turn.finished_at = perf_counter()
        self._report(turn, "success" if isinstance(text, str) and text.strip() else "empty")
        if not isinstance(text, str) or not text.strip():
            self._settle_scope(turn.item, expected=turn.scope)
        return text

    def _reset_early(self, turn):
        bridge = getattr(self._runner, "_semantic_interrupt", None)
        if bridge is not None:
            bridge.retire_early(turn.item, id(turn))

    def _retire(self, turn):
        self._reset_early(turn)
        self._report(turn, "failed" if turn.failed else "cancelled")
        if turn.stream is not None:
            turn.stream.cancel()
        if turn.result is not None and not turn.result.done():
            turn.result.cancel()
        self.forget_managed_item(turn.item, discarded=True, cancel=False)

    def forget_managed_item(self, item, *, discarded=False, cancel=True):
        if cancel:
            turn = self._committed.pop(item, None) or self._inflight.get(item)
            if turn is not None:
                self._report(turn, "failed" if turn.failed else "cancelled")
                if turn.stream is not None:
                    turn.stream.cancel()
                if turn.result is not None and not turn.result.done():
                    turn.result.cancel()
        # Only an exact, successfully resolved final which Native has now
        # adopted may make the scope reusable. A successful Worker result
        # alone (before response-judge or merge verification) is insufficient.
        self._settle_scope(item, adopted=not discarded and item in self._adoptable)
        revision = self._partials.pop(item, None)
        if revision is not None and discarded:
            self._emit_partial(item, revision + 1, "", discarded=True)

    def prepare_commit(self, **kwargs):
        original = super().prepare_commit(**kwargs)
        reservation = _ManagedReservation(self, original.operation_id, original._raw, original.payload)
        self.reservations[-1] = reservation
        turn, self._live = self._live, None
        self._prefix = b""
        self._poisoned = False
        if turn is not None:
            self._reset_early(turn)
            if (turn.failed or not reservation.payload or not reservation.payload.get("is_speech") or
                    turn.sent != len(reservation._raw) or turn.digest.digest() != hashlib.sha256(reservation._raw).digest()):
                self._retire(turn)
            else:
                self._reserved[reservation.operation_id] = (reservation, turn)
        return reservation

    def _settle_reservation(self, reservation, *, commit):
        entry = self._reserved.pop(reservation.operation_id, None)
        if not commit:
            doomed = [turn for reserved, turn in self._reserved.values() if not reserved.active]
            self._reserved = OrderedDict((key, value) for key, value in self._reserved.items() if value[0].active)
            if entry is not None:
                doomed.append(entry[1])
            if self._live is not None:
                doomed.append(self._live)
                self._live = None
            for turn in doomed:
                self._retire(turn)
            self._poisoned = bool(self.buffer)
            return
        if entry is None:
            return
        _, turn = entry
        old = self._committed.pop(turn.item, None)
        if old is not None:
            self._retire(old)
            self._retire(turn)
            return
        # Actual native commit accepted the reserved PCM. End the provider
        # task now, even if a previous reply is still playing.
        turn.committed_at = perf_counter()
        turn.result = asyncio.create_task(self._finish(turn))
        turn.result.add_done_callback(lambda task: None if task.cancelled() else task.exception())
        self._committed[turn.item] = turn

    @staticmethod
    def _segments(payload, raw):
        segments = payload.get("committed_audio_segments")
        last = payload.get("realtime_item_id")
        if segments is None:
            return [(last, raw)]
        if not isinstance(segments, list) or not 1 <= len(segments) <= MAX_RETAINED:
            raise ValueError
        result, offset = [], 0
        for segment in segments:
            if not isinstance(segment, dict):
                raise ValueError
            item, n = segment.get("item_id"), segment.get("byte_count")
            if (not isinstance(item, str) or type(n) is not int or n <= 0 or n % 4
                    or offset + n > len(raw)):
                raise ValueError
            result.append((item, raw[offset:offset+n]))
            offset += n
        if offset != len(raw) or result[-1][0] != last or len({x[0] for x in result}) != len(result):
            raise ValueError
        return result

    async def resolve_managed(self, route_json, payload):
        turns = []
        items = []
        ok = False
        try:
            if (payload.get("format") != "pcm_f32le" or payload.get("sample_rate_hz") != 16000):
                raise ValueError
            raw = base64.b64decode(payload["audio"], validate=True)
            segments = self._segments(payload, raw)
            items = [item for item, _ in segments]
            for item, chunk in segments:
                turn = self._committed.pop(item, None)
                if turn is None:
                    raise ValueError
                turns.append(turn)
                self._inflight[item] = turn
                if (turn.route_json != route_json or turn.sent != len(chunk)
                        or turn.digest.digest() != hashlib.sha256(chunk).digest()):
                    raise ValueError
            values = []
            for turn in turns:
                # Cancelling this waiter propagates to the remote task; a
                # cancelled remote job is a turn failure, not a session close.
                try:
                    value = await turn.result
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                    raise ManagedASRRequestFailure("Streaming ASR cancelled") from None
                if not isinstance(value, str) or len(value) > MAX_TEXT:
                    raise ValueError
                values.append(value.strip())
            text = " ".join(value for value in values if value)
            if not text:
                raise EmptyASRTranscript("API ASR returned no transcript")
            if len(text) > MAX_TEXT:
                raise ValueError
            # Upstream's deferred merge is a single model submission. Keep
            # that established aggregate contract and retire the prior
            # interim bubbles; the final is emitted once for its current ID.
            for item in items[:-1]:
                self.forget_managed_item(item, discarded=True, cancel=False)
            self._adoptable.add(items[-1])
            ok = True
            return text
        except EmptyASRTranscript:
            raise
        except asyncio.CancelledError:
            raise
        except Exception:
            raise ManagedASRRequestFailure("Streaming ASR result unavailable for committed input") from None
        finally:
            for turn in turns:
                self._inflight.pop(turn.item, None)
                if not ok:
                    self._retire(turn)
            if not ok:
                for item in items:
                    self.forget_managed_item(item, discarded=True)

    def discard_uncommitted_prefix(self):
        size = super().discard_uncommitted_prefix()
        if self._live is not None:
            self._retire(self._live)
            self._live = None
        self._prefix = b""
        self._poisoned = False
        return size

    def invalidate_streams(self):
        self.managed_generation += 1
        # Configuration updates may leave buffered PCM in the native owner;
        # never resubmit a prefix already sent using an older configuration.
        if self._live is not None:
            self._retire(self._live)
            self._live = None
        for _, turn in self._reserved.values():
            self._retire(turn)
        for turn in (*self._committed.values(), *self._inflight.values()):
            self._retire(turn)
        self._reserved.clear()
        self._committed.clear()
        self._inflight.clear()
        for item in tuple(self._partials):
            self.forget_managed_item(item, discarded=True, cancel=False)
        for item in tuple(self._scope_items):
            self._settle_scope(item)
        if self._idle_scope is not None:
            self._retire_scope(self._idle_scope[0])
        self._prefix = b""
        self._poisoned = bool(self.buffer)

    def clear(self):
        self.invalidate_streams()
        super().clear()
        self._poisoned = False
