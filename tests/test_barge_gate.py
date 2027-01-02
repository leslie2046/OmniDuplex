"""CPU-only tests for actual scored-frame evidence and owner-scoped interruption."""
import ast
import os
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import cast
from unittest.mock import patch

from omniduplex_native.barge_gate import BargeGate


class GateTests(unittest.TestCase):
    def test_ten_frames_includes_onset_and_partial_packets(self):
        g = BargeGate()
        for _ in range(9):
            self.assertFalse(g.observe([True], "old"))
            self.assertFalse(g.observe([], "old"))
        self.assertTrue(g.observe([True], "old"))

    def test_low_frame_breaks_continuity_and_owner_change_never_retargets(self):
        g = BargeGate()
        self.assertFalse(g.observe([True] * 9 + [False] + [True] * 9, "old"))
        self.assertFalse(g.observe([True], "new"))
        self.assertFalse(g.observe([True] * 20, "new"))
        self.assertTrue(g.observe([False] + [True] * 10, "new"))

    def test_speech_starting_without_overlap_cannot_interrupt_later_reply(self):
        g = BargeGate()
        self.assertFalse(g.observe([True] * 9, None))
        self.assertFalse(g.observe([True] * 10, "new"))
        g.reset()
        self.assertFalse(g.observe([True] * 9, "new"))


class PinnedVadTests(unittest.TestCase):
    def test_actual_scored_evidence_excludes_padding_and_partial_frames(self):
        root = os.environ.get("OMNI_BARGE_PINNED_SOURCE")
        if not root:
            self.skipTest("pinned Native source not supplied")
        # Extract actual CPU-only pinned frame loop and result dataclass.
        import numpy as np
        tree = ast.parse((Path(root)/"engine/duplex/vad.py").read_text())
        def node(name):
            return next(x for x in tree.body if isinstance(x, ast.ClassDef) and x.name==name)
        cls = node("SileroStreamingVAD")
        cls.body = [x for x in cls.body if isinstance(x, ast.FunctionDef) and x.name in {"frame_steps"}]
        m = ModuleType("test_pinned_barge_vad")
        m.__dict__.update(dataclass=dataclass,np=np,cast=cast,
                          FrameScoreRequest=lambda frame:frame,SILERO_VAD_MIN_THRESHOLD=.15)
        future = ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0)
        with patch.dict(sys.modules,{m.__name__:m}):
            exec(compile(ast.fix_missing_locations(ast.Module(body=[future,node("StreamingVADResult"),cls],type_ignores=[])),"<pinned vad>","exec"),m.__dict__)
        detector=m.SileroStreamingVAD()
        detector._WINDOW_SAMPLES=512
        detector._SAMPLE_RATE_HZ=16000
        detector.config=SimpleNamespace(threshold=.5,min_speech_duration_ms=96,silence_duration_ms=500,prefix_padding_ms=300)
        detector._pending=np.empty(0,dtype=np.float32)
        detector._speech_active=False
        detector._candidate_samples=detector._silence_samples=detector._processed_samples=detector._stream_start_ms=0
        detector._candidate_start_sample=None
        def process(samples, scores):
            gen=detector.frame_steps(np.zeros(samples,dtype=np.float32))
            used=iter(scores)
            try:
                next(gen)
                while True:
                    gen.send(next(used))
            except StopIteration as stop:
                return stop.value
        gate=BargeGate()
        first=process(256,[])
        self.assertEqual(first.frame_speech,())
        self.assertFalse(gate.observe(first.frame_speech,"old"))
        first=process(256,[.8])
        self.assertEqual(first.frame_speech,(True,))
        self.assertFalse(first.speech_started)
        self.assertFalse(gate.observe(first.frame_speech,"old"))
        onset=process(1024,[.9,.9])
        self.assertTrue(onset.speech_started)
        self.assertEqual(onset.speech_start_ms,0) # padded timestamp not counted
        self.assertFalse(gate.observe(onset.frame_speech,"old"))
        self.assertFalse(gate.observe(process(3072,[.8]*6).frame_speech,"old"))
        self.assertTrue(gate.observe(process(512,[.8]).frame_speech,"old"))
        pause=process(512,[.4])
        self.assertTrue(pause.speech_active) # hysteresis keeps utterance active
        self.assertEqual(pause.frame_speech,(False,))


class PinnedRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_append_path_keeps_audio_and_cancels_once(self):
        root = os.environ.get("OMNI_BARGE_PINNED_SOURCE")
        if not root:
            self.skipTest("pinned Native source not supplied")
        import uuid
        from types import SimpleNamespace as B
        from unittest.mock import Mock, AsyncMock
        tree = ast.parse((Path(root)/"engine/duplex/session/runner.py").read_text())
        cls=next(x for x in tree.body if isinstance(x,ast.ClassDef) and x.name=="DuplexSessionRunner")
        cls.body=[x for x in cls.body if isinstance(x,ast.AsyncFunctionDef) and x.name in {"_append_detected_audio","_maybe_commit_vad_turn"}]
        future=ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0)
        pol=B(BARGE_IN_ON_SPEECH=B(value="barge_in_on_speech"))
        state=B(OPEN="open")
        scope=dict(uuid=uuid,DuplexOverlapPolicy=pol,DuplexSessionState=state,DuplexLeaseActivity=B(APPEND=1),
            note_input_append=lambda *a,**k:[],discard_pending_input_audio=lambda *a:[],
            helpers=B(response_in_progress=lambda s,t:s.active_response_id is not None, assistant_playback_active=lambda s:False,
                      overlap_decision_event=lambda *a:None,audio_payload_size_bytes=lambda p:len(p.get("audio",""))),
            overlap_policy=B(event_requests_barge_in=lambda e:e.get("force_barge_in",False),
                input_looks_like_speech=lambda s,e,p:e.get("is_speech",False),
                decide=lambda s,e,p,**k:({"action":"listen","buffer_audio":True,"defer_runtime_append":True}
                    if s.config.overlap_policy == "listen_only" else
                    {"action":"barge_in" if e.get("is_speech") or e.get("force_barge_in") else "drop"}),
                input_audio_duration_ms=lambda *a:32,should_force_listen_for_auto_response_overlap=lambda *a,**k:False),
            Commit=lambda **kw:kw,resolve_commit=lambda *a:B(events=[],payload={"realtime_item_id":"input"}))
        exec(compile(ast.fix_missing_locations(ast.Module(body=[future,cls],type_ignores=[])),"<pinned runner>","exec"),scope)
        r=scope["DuplexSessionRunner"]()
        r.plugin=B(input_audio_channels=1)
        r.tool_input=B(replaying_item=False)
        r._input_clock=None
        r._barge_gate=BargeGate()
        r.run=B(closing=False)
        r.tasks=B()
        s=r.session=B(state="open",epoch=1,config_generation=1,active_response_id="old",last_response_id=None,
            config=B(overlap_policy="barge_in_on_speech"),capabilities=B(supports_turn_commit_only=True,supports_barge_in=True,
                supports_core_resumable_request=False,chunk_period_ms=1000,allows_video_without_audio=lambda:False),
            reserve_input_bytes=lambda *a,**k:True, release_input_bytes=lambda *a:None,release_buffered_input_bytes=lambda:None,
            mark_user_input_activity=lambda:None,touch_lease=lambda *_:None)
        class Buffer:
            pending_byte_count=0
            def __init__(self):
                self.pcm=[]
            def has_pending(self):return bool(self.pcm)
            def prepare_append(self,payload,**kw):
                self.pcm.append(payload["audio"])
                self.pending_byte_count+=len(payload["audio"])
            def discard_uncommitted_prefix(self):
                size=self.pending_byte_count
                self.clear()
                return size
            def clear(self):
                self.pcm.clear()
                self.pending_byte_count=0
        buffer=Buffer()
        r.model_state=B(audio_buffer=buffer,input_since_commit=False,speech_since_commit=False)
        r.manager=B(runtime_config=B(max_pending_input_bytes_per_session=10000))
        r.control=B(vad_turn_in_progress=lambda:False)
        r._require_projector=Mock(return_value=B(input_audio_buffer_has_audio=False,
                                                 input_audio_buffer_has_independent_video=False))
        r._emit_events=Mock();r.emit=Mock()
        r._session_auto_responds=lambda:False
        r._mark_pending_silence_superseded=Mock();r._reset_failed_append_tail=Mock()
        r._on_commit=AsyncMock()
        r._discard_short_overlap_ack=Mock()
        async def cancel(e,d):
            s.active_response_id=None
            return True
        r._barge_in_for_overlap=AsyncMock(side_effect=cancel)
        for i in range(10):
            # 3rd frame is VAD onset; earlier frames still buffered.
            vad=B(frame_speech=(True,),is_speech=i>=2,should_commit=False)
            await r._append_detected_audio({"audio":str(i),"format":"pcm16","sample_rate_hz":16000,"is_speech":i>=2},vad)
            self.assertEqual(r._barge_in_for_overlap.await_count,1 if i==9 else 0)
        self.assertEqual(buffer.pcm,list(map(str,range(10))))
        # A separate subthreshold overlap resolved at its real commit boundary.
        s.active_response_id="next"
        r._barge_gate.reset();buffer.clear();r.model_state.speech_since_commit=False
        await r._append_detected_audio({"audio":"short","format":"pcm16","sample_rate_hz":16000,"is_speech":True},
            B(frame_speech=(True,)*3,is_speech=True,should_commit=False))
        await r._maybe_commit_vad_turn(B(should_commit=True,create_response=True))
        r._discard_short_overlap_ack.assert_called_once()
        r._on_commit.assert_not_awaited()
        self.assertEqual(r._barge_in_for_overlap.await_count,1)


        async def append(scores, **event_extra):
            await r._append_detected_audio({"audio":"data","format":"pcm16","sample_rate_hz":16000,"is_speech":True,**event_extra},
                B(frame_speech=tuple(scores),is_speech=True,should_commit=False))

        # Old playback ends naturally during a pending onset. It must not
        # cancel anything and the ordinary commit is allowed once idle.
        r._barge_gate.reset();buffer.clear();s.active_response_id="old2"
        await append([True]*5)
        s.active_response_id=None
        await append([True]*5)
        await r._maybe_commit_vad_turn(B(should_commit=True,create_response=True))
        self.assertEqual(r._on_commit.await_count,1)
        self.assertEqual(r._barge_in_for_overlap.await_count,1)

        # Same continuous run cannot retarget a replacement response/epoch.
        r._barge_gate.reset();buffer.clear();s.active_response_id="old3"
        await append([True]*9)
        s.active_response_id="replacement";s.epoch+=1
        await append([True]*20)
        self.assertEqual(r._barge_in_for_overlap.await_count,1)
        # Discrete new onset after a real low-probability frame qualifies.
        await append([False]+[True]*10)
        self.assertEqual(r._barge_in_for_overlap.await_count,2)

        # Both semantic interruption and normal listen-only use upstream
        # listen_only. Neither should acquire a gate or cancel old output.
        for semantic in (False, True):
            s.config.overlap_policy="listen_only"
            s.runtime_config={"semantic_interrupt":semantic}
            s.active_response_id="retained"
            r._barge_gate.reset();buffer.clear()
            await append([True]*12)
            self.assertEqual(r._barge_in_for_overlap.await_count,2)
            self.assertEqual(r._barge_gate.run,0)

        # Explicit protocol barge-in remains on the original immediate path.
        s.config.overlap_policy="barge_in_on_speech"
        await append([],force_barge_in=True)
        self.assertEqual(r._barge_in_for_overlap.await_count,3)


class PinnedSegmentTests(unittest.TestCase):
    def test_semantic_frame_evidence_merges_in_wire_order_without_counting_partial(self):
        root=os.environ.get("OMNI_BARGE_PINNED_SOURCE")
        if not root:
            self.skipTest("pinned Native source not supplied")
        import base64
        import numpy as np
        tree=ast.parse((Path(root)/"engine/duplex/turn_detection.py").read_text())
        def node(name):
            return next(n for n in tree.body if isinstance(n,(ast.ClassDef,ast.FunctionDef)) and n.name==name)
        m=ModuleType("test_pinned_barge_segments")
        m.__dict__.update(dataclass=dataclass,np=np,base64=base64)
        future=ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0)
        with patch.dict(sys.modules,{m.__name__:m}):
            exec(compile(ast.fix_missing_locations(ast.Module(body=[future,node("TurnDetectionResult"),
                node("TurnDetectionSegment"),node("_frame_steps"),node("_segment_steps")],type_ignores=[])),"<pinned segment>","exec"),m.__dict__)
        result=m.TurnDetectionResult
        class Detector:
            def __init__(self):
                self.vad=SimpleNamespace(samples_until_frame=512,decode_audio=lambda *a,**k:np.zeros(512*4+100,dtype=np.float32))
                self.i=0
            def _sample_steps(self,samples):
                self.i+=1
                evidence=(self.i!=2,) if len(samples)==512 else ()
                if False:yield None
                return result(is_speech=True,speech_active=True,speech_probability=0.8 if self.i!=2 else 0.1,
                    backend="semantic_vad",frame_speech=evidence)
        gen=m._segment_steps(Detector(),"fixture",fmt="pcm16",sample_rate_hz=16000)
        with self.assertRaises(StopIteration) as finished:
            next(gen)
        segments=finished.exception.value
        self.assertEqual(len(segments),1)
        self.assertEqual(segments[0].result.frame_speech,(True,False,True,True))
        self.assertEqual(segments[0].result.speech_probability,0.8)
        self.assertNotIn("frame_speech",segments[0].result.as_payload())

if __name__=="__main__":
    unittest.main()
