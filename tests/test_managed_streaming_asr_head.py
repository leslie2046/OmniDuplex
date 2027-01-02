"""Managed ASR Head lifecycle, independent of the paid provider.

In the pinned runtime image these use the real framework base types. On a
CPU-only source checkout set OMNI_ASR_PINNED_SOURCE to the vllm_omni package
directory; use real reservation/event source and stub only abstract base types.
"""
import asyncio
import base64
import hashlib
import hmac
import importlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
from types import ModuleType, SimpleNamespace as B
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from omniduplex_native import local_asr_parameters as local
from omniduplex_native.asr_stream_binding import committed_recognition
from omniduplex_native.api_asr_routes import ASR_INFO
from omniduplex_native.api_asr_worker import EmptyASRTranscript, ManagedASRRequestFailure


def load_head():
    pinned = os.environ.get("OMNI_ASR_PINNED_SOURCE")
    if not pinned:
        from omniduplex_native import managed_streaming_asr
        return managed_streaming_asr
    root = Path(pinned)
    parent_names = ["vllm_omni", "vllm_omni.engine", "vllm_omni.engine.duplex",
                    "vllm_omni.protocol", "vllm_omni.protocol.realtime"]
    modules = {}
    for name in parent_names:
        m = ModuleType(name)
        m.__path__ = []
        modules[name] = m
    stub = ModuleType("vllm_omni.engine.duplex.plugin")
    stub.PcmAppendBuffer = type("Buffer", (), {})
    stub.PcmAppendReservation = type("Reservation", (), {})
    modules[stub.__name__] = stub
    with patch.dict(sys.modules, modules):
        for key, path in [
            ("vllm_omni.engine.duplex.pcm_reservation", "engine/duplex/pcm_reservation.py"),
            ("vllm_omni.protocol.realtime.events", "protocol/realtime/events.py"),
        ]:
            spec = importlib.util.spec_from_file_location(key, root / path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[key] = module
            spec.loader.exec_module(module)
        # Keep the isolated fixture out of other tests.
        for key in ("omniduplex_native.pcm", "omniduplex_native.managed_streaming_asr"):
            sys.modules.pop(key, None)
        return importlib.import_module("omniduplex_native.managed_streaming_asr")


ROUTE = json.dumps({"route": "oda_" + "a" * 60, "connection_ref":"asr:p", "model_id":"seed-asr-realtime-2.0",
                    "parameters": {"delay":"medium"}}, separators=(",", ":"))


class FakeStream:
    def __init__(self, route, *, on_partial, session_id=None):
        self.route, self.on_partial, self.scope = route, on_partial, session_id
        self.raw = []
        self.finishes = 0
        self.cancelled = False
        self.final = asyncio.Event()
        self.value = "真实文本"
        self.fail_append = False

    def append(self, raw):
        if self.fail_append:
            raise ManagedASRRequestFailure("capacity")
        self.raw.append(raw)

    def cancel(self):
        self.cancelled = True
        self.final.set()

    async def finish(self):
        self.finishes += 1
        await self.final.wait()
        if self.cancelled:
            raise ManagedASRRequestFailure("cancelled")
        return self.value


class HeadLifecycle(IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.head = load_head()

    def setUp(self):
        self.events = []
        self.streams = []
        self.scope_closes = []
        self.close_barrier = asyncio.Event()
        self.close_barrier.set()

        async def close_scope(scope):
            await self.close_barrier.wait()
            self.scope_closes.append(scope)

        def factory(route, on_partial, *, session_id):
            stream = FakeStream(route, on_partial=on_partial, session_id=session_id)
            self.streams.append(stream)
            return stream
        self.buffer = self.head.ManagedCommitBuffer(stream_factory=factory, scope_closer=close_scope)
        self.projector = B(active_input_item_id=None)
        self.runner = B(session=B(runtime_config={ASR_INFO: ROUTE}, epoch=1),
                        run=B(closing=False), out=B(projector=self.projector),
                        control=B(_detector=B(config=B(prefix_padding_ms=300))),
                        emit=self.events.append)

    def payload(self, raw, speech=True):
        return {"audio":base64.b64encode(raw).decode(), "format":"pcm_f32le",
                "sample_rate_hz":16000, "is_speech":speech}

    def accepted(self, raw, *, onset=False, active=True, speech=True):
        vad = B(speech_started=onset, speech_active=active, should_commit=False)
        payload = self.buffer.add_prefix(self.runner, self.payload(raw, speech), vad)
        self.buffer.prepare_append(payload, operation_id="append", chunk_period_ms=1000, allow_emit=False)
        self.buffer.accepted(self.runner, self.projector, vad, payload)

    def commit(self, item):
        reservation = self.buffer.prepare_commit(operation_id=item, chunk_period_ms=1000)
        reservation.commit()
        return {**reservation.payload, "realtime_item_id":item}

    async def test_ready_preconnect_owns_scope_until_first_input_and_clear(self):
        started=[]
        self.runner.control=B(_config=B())
        async def fake():
            await asyncio.Future()
        def hint(scope,route):
            started.append((scope,route))
            return asyncio.create_task(fake())
        with patch.object(self.head,"schedule_preconnect",side_effect=hint):
            self.buffer.schedule_preconnect(self.runner)
            self.buffer.schedule_preconnect(self.runner)
            self.assertEqual(len(started),1)
            scope=started[0][0]
            self.assertEqual(self.buffer._scope_for_turn("part",ROUTE),scope)
            self.buffer.invalidate_streams()
            await asyncio.sleep(0)
            self.assertIn(scope,self.scope_closes)
            self.assertTrue(self.buffer._preconnect_task is None)

    async def test_optional_provider_segment_only_at_long_natural_pause(self):
        stream = B(segment=lambda: calls.append(True))
        calls = []
        turn = B(stream=stream, sent=20*16000*4, last_segment_sent=0, silent_frames=0)
        self.buffer._maybe_segment(turn, B(should_commit=False,speech_active=True,frame_speech=(True,)*15))
        self.assertEqual(calls, [])
        self.buffer._maybe_segment(turn, B(should_commit=False,speech_active=True,frame_speech=(False,)*9))
        self.assertEqual(calls, [])
        self.buffer._maybe_segment(turn, B(should_commit=False,speech_active=True,frame_speech=(False,)))
        self.assertEqual(calls, [True])
        self.buffer._maybe_segment(turn, B(should_commit=False,speech_active=True,frame_speech=(False,)*20))
        self.assertEqual(calls, [True])
        turn.sent += 20*16000*4
        self.buffer._maybe_segment(turn, B(should_commit=True,speech_active=False,frame_speech=(False,)*20))
        self.assertEqual(calls, [True])

    async def test_early_stop_then_continue_same_live_stream_and_commit(self):
        from omniduplex_native.semantic_interrupt_runner import EarlyOwner, RunnerSemanticInterrupt, RUNTIME
        from unittest.mock import Mock, AsyncMock
        r = self.runner
        r.session.runtime_config[RUNTIME] = True
        r.session.config_revision = 1
        r.session.active_response_id = "old-reply"
        r.session.last_response_id = "old-reply"
        r._input_clock = None
        r.model_state = B(audio_buffer=self.buffer, input_since_commit=True, speech_since_commit=True)
        async def stop(event, decision):
            self.assertEqual(decision, {"cancel_reason":"semantic_early_interrupt", "preserve_live_input":True})
            r.session.epoch += 1
            r.session.active_response_id = None
            return True
        r._barge_in_for_overlap = stop
        r._start_append = AsyncMock()
        bridge = r._semantic_interrupt = RunnerSemanticInterrupt(
            r, B(assistant_playback_active=lambda _:False), lambda *_:None)
        # Simulate authorised native mailbox verdict without provider/LLM.
        bridge.early = B(reset=Mock(), observe=Mock(), is_current=lambda _:True)
        self.projector.active_input_item_id = "item1"
        bridge.note_events([B(wire_type="input_audio_buffer.speech_started", item_id="item1")])
        self.accepted(b"a"*2048,onset=True)
        stream = self.streams[0]
        stream.on_partial("请停一下")
        owner = bridge.early_owner
        self.assertEqual(owner, EarlyOwner(bridge.owner(),"item1","old-reply",id(self.buffer._live),ROUTE))
        self.assertTrue(await bridge.early_stop(B(owner=owner,revision=1,text="请停一下")))
        self.assertEqual(r.session.epoch,2)
        self.assertFalse(stream.cancelled)
        self.assertEqual(len(self.streams),1)
        self.accepted(b"b"*2048)
        self.assertEqual(b"".join(stream.raw), b"a"*2048+b"b"*2048)
        self.assertFalse(bridge.commit({"type":"input_audio_buffer.commit"},input_id="item1",create_response=True))
        payload = self.commit("item1")
        stream.final.set()
        self.assertEqual(await committed_recognition(self.buffer, ROUTE, payload),"真实文本")
        self.assertEqual(stream.finishes,1)
        self.assertEqual(r._start_append.await_count,0)
        self.assertFalse(await bridge.early_stop(B(owner=owner,revision=1,text="请停一下")))

    async def test_onset_precedes_barge_gate_and_continuous_partial_final_same_item(self):
        prefix = b"p" * 2048
        self.buffer.note_dropped_prefix(self.runner, self.payload(prefix, False),
                                        B(speech_started=False, speech_active=False, should_commit=False))
        self.assertFalse(self.streams)
        self.projector.active_input_item_id = "item1"
        self.accepted(b"a"*2048, onset=True)
        stream = self.streams[0]
        self.assertEqual(b"".join(stream.raw), prefix+b"a"*2048)
        stream.on_partial("临时")
        self.assertEqual(self.events[-1]["partial_transcript"], "临时")
        self.assertEqual(self.head.project_partial(self.events[-1])[0].to_realtime()["item_id"], "item1")
        # A 320ms qualification may cancel the assistant and advance epoch;
        # the same user input must not lose or replay its speech.
        self.runner.session.epoch += 1
        self.accepted(b"b"*2048)
        self.assertEqual(b"".join(stream.raw), prefix+b"a"*2048+b"b"*2048)
        self.assertEqual(len(self.streams), 1)
        p = self.commit("item1")
        self.assertEqual(base64.b64decode(p["audio"]), b"".join(stream.raw))
        await asyncio.sleep(0)
        self.assertEqual(stream.finishes, 1)
        frozen = len(self.events)
        stream.on_partial("迟到")
        self.assertEqual(len(self.events), frozen)
        with self.assertLogs(self.head.logger, level="INFO") as logs:
            stream.final.set()
            self.assertEqual(await committed_recognition(self.buffer, ROUTE, p), "真实文本")
        self.assertEqual(len(logs.output), 1)
        for field in ("onset_to_first_partial_ms", "onset_to_commit_ms", "onset_to_final_ms", "commit_to_final_ms"):
            self.assertIn(field+"=", logs.output[0])
        for forbidden in ("真实文本", "临时", "item1", "oda_", "seed-asr"):
            self.assertNotIn(forbidden, logs.output[0])
        with self.assertRaises(ManagedASRRequestFailure):
            await committed_recognition(self.buffer, ROUTE, p)
        self.assertEqual(len(self.streams), 1)

    async def test_scope_reuse_only_after_native_adoption(self):
        self.projector.active_input_item_id = "first"
        self.accepted(b"a"*2048, onset=True)
        old=self.streams[-1]
        p=self.commit("first")
        old.final.set()
        self.assertEqual(await committed_recognition(self.buffer, ROUTE, p), "真实文本")
        self.buffer.forget_managed_item("first")
        self.assertEqual(self.scope_closes, [])
        self.projector.active_input_item_id = "second"
        self.accepted(b"b"*2048, onset=True)
        newer=self.streams[-1]
        self.assertEqual(old.scope,newer.scope)
        p=self.commit("second")
        newer.final.set()
        self.assertEqual(await committed_recognition(self.buffer, ROUTE, p), "真实文本")
        self.buffer.forget_managed_item("second")
        self.buffer.clear()
        await asyncio.sleep(0)
        self.assertEqual(self.scope_closes, [old.scope])

    async def test_overlap_never_reuses_unadopted_or_discarded_scope(self):
        self.projector.active_input_item_id = "first"
        self.accepted(b"a"*2048,onset=True)
        first=self.streams[-1]
        p=self.commit("first")
        first.final.set()
        self.assertEqual(await committed_recognition(self.buffer, ROUTE, p), "真实文本")
        self.projector.active_input_item_id = "second"
        self.accepted(b"b"*2048,onset=True)
        second=self.streams[-1]
        self.assertNotEqual(first.scope,second.scope)
        # Simulate delayed old close RPC while a new scope is active.
        self.close_barrier.clear()
        self.buffer.forget_managed_item("first",discarded=True)
        await asyncio.sleep(0)
        self.assertFalse(second.cancelled)
        p=self.commit("second")
        second.final.set()
        self.assertEqual(await committed_recognition(self.buffer, ROUTE, p), "真实文本")
        self.buffer.forget_managed_item("second")
        self.close_barrier.set()
        await asyncio.sleep(0)
        self.assertEqual(self.scope_closes,[first.scope])
        self.projector.active_input_item_id="third"
        self.accepted(b"c"*2048,onset=True)
        third=self.streams[-1]
        self.assertEqual(second.scope,third.scope)
        await self.buffer.shutdown_asr_pool()
        self.assertTrue(third.cancelled)
        self.assertEqual(set(self.scope_closes),{first.scope,second.scope})
        self.assertEqual(len(self.scope_closes),2)

    async def test_rollback_scope_cannot_be_reused(self):
        self.projector.active_input_item_id="bad"
        self.accepted(b"a"*1280,onset=True)
        first=self.streams[-1]
        reservation=self.buffer.prepare_commit(operation_id="bad",chunk_period_ms=1000)
        reservation.rollback()
        self.assertTrue(first.cancelled)
        self.buffer.clear()
        self.projector.active_input_item_id="new"
        self.accepted(b"b"*1280,onset=True)
        second=self.streams[-1]
        self.assertNotEqual(first.scope,second.scope)
        await asyncio.sleep(0)
        self.assertIn(first.scope,self.scope_closes)
        self.assertNotIn(second.scope,self.scope_closes)
        await self.buffer.shutdown_asr_pool()

    async def test_waiting_terminal_cleared_or_replaced_cannot_reach_judge(self):
        self.projector.active_input_item_id = "old"
        self.accepted(b"a"*1280, onset=True)
        stream = self.streams[0]
        stream.on_partial("临时")
        payload = self.commit("old")
        task = asyncio.create_task(committed_recognition(self.buffer, ROUTE, payload))
        await asyncio.sleep(0)
        self.buffer.clear()
        with self.assertRaises(ManagedASRRequestFailure):
            await task
        self.assertTrue(stream.cancelled)
        self.assertTrue(self.events[-1]["discarded"])
        self.projector.active_input_item_id = "next"
        self.accepted(b"b"*1280, onset=True)
        before = len(self.events)
        stream.on_partial("迟到")
        self.assertEqual(len(self.events), before)
        second = self.commit("next")
        self.streams[-1].value = "下一轮"
        self.streams[-1].final.set()
        self.assertEqual(await committed_recognition(self.buffer, ROUTE, second), "下一轮")

    async def test_valid_deferred_merge_and_wrong_bytes_do_not_reupload(self):
        parts = []
        for idx, raw in enumerate((b"a"*1280, b"b"*1280)):
            item = f"input{idx}"
            self.projector.active_input_item_id = item
            self.accepted(raw, onset=True)
            parts.append(self.commit(item))
            self.streams[-1].value = f"分句{idx}"
            self.streams[-1].final.set()
        merged = {**parts[-1], "audio":base64.b64encode(b"a"*1280+b"b"*1280).decode(),
                  "committed_audio_segments":[{"item_id":"input0","byte_count":1280},
                                              {"item_id":"input1","byte_count":1280}]}
        self.assertEqual(await committed_recognition(self.buffer, ROUTE, merged), "分句0 分句1")
        self.assertEqual(len(self.streams), 2)
        self.projector.active_input_item_id = "new"
        self.accepted(b"c"*1280, onset=True)
        payload = self.commit("new")
        payload["audio"]=base64.b64encode(b"d"*1280).decode()
        with self.assertRaises(ManagedASRRequestFailure):
            await committed_recognition(self.buffer, ROUTE, payload)
        self.assertTrue(self.streams[-1].cancelled)
        self.assertEqual(len(self.streams), 3)

    async def test_rollback_and_queue_failure_fail_only_this_turn(self):
        self.projector.active_input_item_id = "rollback"
        self.accepted(b"a"*1280, onset=True)
        reservation = self.buffer.prepare_commit(operation_id="rollback", chunk_period_ms=1000)
        reservation.rollback()
        self.assertTrue(self.streams[0].cancelled)
        self.accepted(b"b"*1280)
        payload=self.commit("rollback")
        with self.assertRaises(ManagedASRRequestFailure):
            await committed_recognition(self.buffer, ROUTE, payload)
        self.assertEqual(len(self.streams), 1)
        self.projector.active_input_item_id="failure"
        self.accepted(b"a"*1280, onset=True)
        self.streams[-1].fail_append=True
        self.accepted(b"b"*1280)
        payload=self.commit("failure")
        with self.assertRaises(ManagedASRRequestFailure):
            await committed_recognition(self.buffer, ROUTE, payload)
        self.projector.active_input_item_id="empty"
        self.accepted(b"a"*1280, onset=True)
        payload=self.commit("empty")
        self.streams[-1].value=""
        self.streams[-1].final.set()
        with self.assertRaises(EmptyASRTranscript):
            await committed_recognition(self.buffer, ROUTE, payload)
        self.assertEqual(len(self.streams), 3)

    async def test_unconfirmed_and_local_or_batch_paths_do_not_open_socket(self):
        self.projector.active_input_item_id="prefix"
        self.accepted(b"a"*1280, onset=False, active=False)
        self.assertEqual(self.streams, [])
        self.buffer.clear()
        self.runner.session.runtime_config={}
        self.projector.active_input_item_id="local"
        self.accepted(b"a"*1280, onset=True)
        self.assertEqual(self.streams, [])


class LocalSampling(TestCase):
    @staticmethod
    def token(values, **overrides):
        claims={"route":"local_asr","connection_ref":"asr:local","model_id":local.MODEL,
                "parameters":values,"exp":int(time.time())+60,"nonce":"a"*32,**overrides}
        encoded=base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        sig=hmac.new(b"k"*32, local.DOMAIN+encoded.encode(),hashlib.sha256).hexdigest()
        return "odr1_"+encoded+"."+sig

    def test_proof_is_strict_and_bound_to_actual_model(self):
        value={"temperature":0.25,"max_tokens":512}
        token=self.token(value)
        self.assertEqual(local.verify(token,"k"*32,local.MODEL),value)
        snapshot=local.update(token,"k"*32,local.MODEL,{})
        self.assertEqual(snapshot[local.PARAMETERS],value)
        self.assertEqual(local.update(token,"k"*32,local.MODEL,snapshot),{})
        for options in ({"temperature":True},{"temperature":3},{"max_tokens":2.5},{"max_tokens":0},
                        {"secret":"forbidden"},{}):
            with self.assertRaises(ValueError):
                local.verify(self.token(options),"k"*32,local.MODEL)
        older = "Qwen/Qwen3-ASR-1.7B"
        self.assertEqual(local.verify(self.token(value, model_id=older),"k"*32,older),value)
        # Both declared checkpoints are supported but an exact identity
        # mismatch remains a rejection; never reuse an old model proof.
        for supplied, model in ((token,older),(token,"other"),(self.token(value, route="api"),local.MODEL),
                                (token+"x",local.MODEL)):
            with self.assertRaises(ValueError):
                local.verify(supplied,"k"*32,model)


class PinnedHeadPath(IsolatedAsyncioTestCase):
    """Exercise the actual patched append path without loading GPU runtime."""
    async def test_actual_early_barge_preserves_pcm_and_input_flags(self):
        import ast
        from unittest.mock import Mock, AsyncMock
        from pathlib import Path
        root=os.environ.get("OMNI_ASR_PINNED_SOURCE")
        if not root:
            import vllm_omni
            root=str(Path(vllm_omni.__file__).parent)
        path=Path(root)/"engine/duplex/session/runner.py"
        tree=ast.parse(path.read_text())
        cls=next(x for x in tree.body if isinstance(x,ast.ClassDef) and x.name=="DuplexSessionRunner")
        cls.body=[x for x in cls.body if isinstance(x,ast.AsyncFunctionDef) and x.name=="_barge_in_for_overlap"]
        ns={"helpers": B(assistant_playback_active=lambda _:True)}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[cls],type_ignores=[])),str(path),"exec"),ns)
        r=ns["DuplexSessionRunner"]()
        r.session=B(fence=B(epoch=3),epoch=3,reset_overlap_speech=Mock())
        r.model_state=B(audio_buffer=B(clear_force_listen=Mock(),clear=Mock()),
                        input_since_commit=True,speech_since_commit=True)
        r.tasks=B(cancel_append_tasks=AsyncMock(return_value=True),active_response_task=object())
        r.run=B(closing=False,stream_request_id=None)
        r._input_clock=None
        r.model=B(cancel_data_plane_stream=Mock(return_value=False),signal_cancel_fence=AsyncMock(return_value=True))
        r._interrupt_resident_response=AsyncMock(return_value=False)
        async def cancel(task,*,reason):
            self.assertEqual(reason,"semantic_early_interrupt")
            r.session.epoch=4
            return True
        r._cancel_active_response=cancel
        r._settle_cancelled_units=Mock()
        self.assertTrue(await r._barge_in_for_overlap({},{"cancel_reason":"semantic_early_interrupt","preserve_live_input":True}))
        self.assertEqual(r.session.epoch,4)
        self.assertTrue(r.model_state.speech_since_commit)
        self.assertTrue(r.model_state.input_since_commit)
        r.model_state.audio_buffer.clear.assert_not_called()
        r.model_state.audio_buffer.clear_force_listen.assert_not_called()
        r.session.reset_overlap_speech.assert_not_called()
        self.assertIsNone(r.tasks.active_response_task)

    async def test_actual_runner_starts_at_onset_not_gate_threshold(self):
        import ast
        import uuid
        from unittest.mock import AsyncMock
        from omniduplex_native.barge_gate import BargeGate
        root = os.environ.get("OMNI_ASR_PINNED_SOURCE")
        if not root:
            import vllm_omni
            root = str(Path(vllm_omni.__file__).parent)
        path = Path(root) / "engine/duplex/session/runner.py"
        source = path.read_text()
        self.assertIn("managed_accepted",source)
        tree=ast.parse(source)
        cls=next(x for x in tree.body if isinstance(x,ast.ClassDef) and x.name=="DuplexSessionRunner")
        cls.body=[x for x in cls.body if isinstance(x,ast.AsyncFunctionDef) and x.name=="_append_detected_audio"]
        future=ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0)
        def note(projector, event, *, vad_result, **kw):
            if vad_result.speech_started:
                projector.active_input_item_id="owned"
            return []
        helpers=B(response_in_progress=lambda s,t:s.active_response_id is not None,
                  assistant_playback_active=lambda s:False,
                  overlap_decision_event=lambda *a:None,
                  audio_payload_size_bytes=lambda p:len(base64.b64decode(p.get("audio",""))))
        overlap=B(event_requests_barge_in=lambda e:False,input_looks_like_speech=lambda s,e,p:e.get("is_speech") is True,
                  decide=lambda *a,**k:{"action":"drop"},input_audio_duration_ms=lambda *a:32,
                  should_force_listen_for_auto_response_overlap=lambda *a,**k:False)
        namespace=dict(uuid=uuid,DuplexOverlapPolicy=B(BARGE_IN_ON_SPEECH=B(value="barge_in_on_speech")),
                       DuplexSessionState=B(OPEN="open"),DuplexLeaseActivity=B(APPEND=1),
                       note_input_append=note,discard_pending_input_audio=lambda *a:[],helpers=helpers,overlap_policy=overlap)
        exec(compile(ast.fix_missing_locations(ast.Module(body=[future,cls],type_ignores=[])),str(path),"exec"),namespace)
        runner=namespace["DuplexSessionRunner"]()
        streams=[]
        def factory(route,on_partial,*,session_id):
            stream=FakeStream(route,on_partial=on_partial,session_id=session_id); streams.append(stream); return stream
        async def close_scope(_): pass
        buffer=load_head().ManagedCommitBuffer(stream_factory=factory,scope_closer=close_scope)
        projector=B(active_input_item_id=None,input_audio_buffer_has_audio=False,
                    input_audio_buffer_has_independent_video=False)
        runner.session=B(state="open",epoch=1,config_generation=1,active_response_id="old",
            last_response_id=None,runtime_config={ASR_INFO:ROUTE},config=B(overlap_policy="barge_in_on_speech"),
            capabilities=B(supports_turn_commit_only=True,supports_barge_in=True,supports_core_resumable_request=False,
                           chunk_period_ms=1000,allows_video_without_audio=lambda:False),
            mark_user_input_activity=lambda:None,reserve_input_bytes=lambda *a,**k:True,
            release_input_bytes=lambda *a,**k:None,touch_lease=lambda *a:None)
        runner.tasks=B(); runner.run=B(closing=False); runner.out=B(projector=projector)
        runner.control=B(_detector=B(config=B(prefix_padding_ms=300)),vad_turn_in_progress=lambda:False)
        runner.plugin=B(input_audio_channels=1)
        runner.tool_input=B(replaying_item=False)
        runner._input_clock=None
        runner._barge_gate=BargeGate(); runner._session_auto_responds=lambda:False
        runner._require_projector=lambda:projector
        runner._emit_events=lambda _:None; runner.emit=lambda _:None
        runner._mark_pending_silence_superseded=lambda:None
        runner._reset_failed_append_tail=lambda:None
        runner._maybe_commit_vad_turn=AsyncMock()
        runner.manager=B(runtime_config=B(max_pending_input_bytes_per_session=1000000))
        runner.model_state=B(audio_buffer=buffer,speech_since_commit=False,input_since_commit=False)
        async def barge(*_):
            runner.session.epoch+=1
            runner.session.active_response_id=None
            return True
        runner._barge_in_for_overlap=AsyncMock(side_effect=barge)
        raw=[bytes([i])*2048 for i in range(1,11)]
        for i, frame in enumerate(raw,1):
            vad=B(speech_started=i==3,speech_active=i>=3,is_speech=i>=3,frame_speech=[True],
                  should_commit=False)
            event={"audio":base64.b64encode(frame).decode(),"format":"pcm_f32le","sample_rate_hz":16000,
                   "is_speech":i>=3}
            await runner._append_detected_audio(event,vad)
            self.assertEqual(len(streams),int(i>=3))
            self.assertEqual(runner._barge_in_for_overlap.await_count,int(i>=10))
        self.assertEqual(b"".join(streams[0].raw),b"".join(raw))
        self.assertEqual(streams[0].finishes,0)
        reservation=buffer.prepare_commit(operation_id="commit",chunk_period_ms=1000)
        reservation.commit(); streams[0].final.set()
        self.assertEqual(await buffer.resolve_managed(ROUTE,{**reservation.payload,"realtime_item_id":"owned"}),"真实文本")
        self.assertEqual(streams[0].finishes,1)

    async def test_modality_only_change_does_not_change_stream_identity(self):
        from omniduplex_native.asr_stream_binding import stream_identity
        runner=B(session=B(runtime_config={ASR_INFO:ROUTE},config=B(modalities=["text","audio"]),config_revision=1),
                 control=B(_config={"type":"server_vad"}))
        prior=stream_identity(runner)
        runner.session.config.modalities=["text"]
        runner.session.config_revision+=1
        self.assertEqual(prior,stream_identity(runner))
        runner.control._config={"type":"semantic_vad"}
        self.assertNotEqual(prior,stream_identity(runner))


class LocalSamplingApplication(TestCase):
    def test_actual_stage0_options_do_not_mutate_defaults_or_other_stages(self):
        import ast
        from types import SimpleNamespace
        path=Path(__file__).resolve().parents[1]/"plugins/omniduplex_native/cascade.py"
        cls=next(node for node in ast.parse(path.read_text()).body if isinstance(node,ast.ClassDef) and node.name=="CascadeDuplexPlugin")
        method=next(node for node in cls.body if isinstance(node,ast.FunctionDef) and node.name=="configure_sampling_params")

        class SamplingParams:
            def __init__(self, temperature=0.1,max_tokens=256):
                self.temperature=temperature; self.max_tokens=max_tokens
            def clone(self):
                return SamplingParams(self.temperature,self.max_tokens)
        namespace={"SamplingParams":SamplingParams, "LOCAL_ASR_PARAMETERS":local.PARAMETERS,
                   "ASR_INFO":ASR_INFO,"RequestOutputKind":B(DELTA=1,CUMULATIVE=2,FINAL_ONLY=3)}
        exec(compile(ast.Module(body=[method],type_ignores=[]),str(path),"exec"),namespace)
        configure=namespace["configure_sampling_params"]
        plugin=B(codec=4,api_tts_stage=5,incremental_tts=True,llm=2)
        defaults=tuple(SamplingParams() for _ in range(6))
        params=configure(plugin,runtime_config={local.PARAMETERS:{"temperature":0.2,"max_tokens":512}},defaults=defaults)
        self.assertEqual((params[0].temperature,params[0].max_tokens),(0.2,512))
        for i in range(1,6):
            self.assertEqual((params[i].temperature,params[i].max_tokens),(0.1,256))
        self.assertEqual((defaults[0].temperature,defaults[0].max_tokens),(0.1,256))
        params=configure(plugin,runtime_config={local.PARAMETERS:{"max_tokens":512},ASR_INFO:"remote"},defaults=defaults)
        self.assertEqual(params[0].max_tokens,256)
