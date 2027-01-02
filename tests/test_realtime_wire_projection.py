"""Exercise the pinned upstream projector on CPU without GPU/engine imports."""
import ast
import base64
from contextlib import asynccontextmanager
import asyncio
import json
import os
from pathlib import Path
import runpy
import sys
from types import ModuleType, SimpleNamespace as Box
import unittest
from unittest.mock import AsyncMock, Mock, patch

from omniduplex_native.patch_realtime_wire import EVENT_EDITS, RUNNER_EDITS, EMITTER_EDITS
from omniduplex_native.patch_managed_streaming_asr import RUNNER_EDITS as MANAGED_RUNNER_EDITS


def patched(source, edits):
    for old, new in edits:
        if source.count(new) == 1:
            continue
        if source.count(old) != 1:
            raise AssertionError("pinned source no longer matches: " + old[:60])
        source = source.replace(old, new, 1)
    return source


def exec_module(name, tree, **namespace):
    m = ModuleType(name)
    m.__dict__.update(namespace)
    tree = ast.fix_missing_locations(tree)
    with patch.dict(sys.modules,{name:m}):
        exec(compile(tree,name,"exec"),m.__dict__)
    return m


def without_engine_imports(source):
    tree = ast.parse(source)
    tree.body = [node for node in tree.body
                 if not (isinstance(node,ast.ImportFrom) and (node.module or "").startswith("vllm_omni"))]
    return tree


def pinned_audio(root):
    resampler = runpy.run_path(str(root / "utils/audio_resample.py"))
    audio = exec_module("od_audio", without_engine_imports(
        (root / "protocol/realtime/audio.py").read_text()),
        StreamingAudioResampler=resampler["StreamingAudioResampler"])
    return dict(PCM16OutputStream=audio.PCM16OutputStream, convert_output_audio=audio.convert_output_audio)


class PinnedWireProjection(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = os.environ.get("OMNI_WIRE_PINNED_SOURCE")
        if not root:
            self.skipTest("set OMNI_WIRE_PINNED_SOURCE to exact upstream vllm_omni source")
        self.root = Path(root)

    async def test_pinned_emitter_coalesces_only_passive_overlap_states(self):
        wire = runpy.run_path(str(self.root/"protocol/realtime/events.py"))
        duplex = exec_module("od_overlap_typed",without_engine_imports(
            (self.root/"protocol/duplex/events.py").read_text()),
            **{k:v for k,v in wire.items() if not k.startswith("__")},
            realtime_events=Box(**wire),REALTIME_ERROR_TYPES_BY_CODE={})
        src = patched((self.root/"engine/duplex/session/emitter.py").read_text(),EMITTER_EDITS)
        self.assertEqual(src,patched(src,EMITTER_EDITS))
        tree=ast.parse(src)
        method=next(n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name=="emit_events")
        emitter=exec_module("od_overlap_emitter",ast.Module(body=[method],type_ignores=[]),
                            DuplexEvent=object)
        helper_tree=ast.parse((self.root/"engine/duplex/session/helpers.py").read_text())
        producer_fn=next(n for n in helper_tree.body if isinstance(n,ast.FunctionDef)
                         and n.name=="overlap_decision_event")
        producer=exec_module("od_overlap_producer",ast.Module(body=[producer_fn],type_ignores=[]),
                             DuplexEngineSession=object,OverlapDecision=duplex.OverlapDecision)
        def owner(sid):
            session=Box(session_id=sid,epoch=1,config_generation=1,turn_id=1,
                        active_request_id="req",active_response_id="resp",last_response_id="prior",
                        config=Box(overlap_policy="listen_only",playback_commit_policy="ack_only"),
                        playback=Box(sent_ms=100,committed_ms=0))
            emitted=[]
            ctx=Box(session=session,manager=Box(emit=lambda _,ev:emitted.extend(ev)))
            out=Box(_ctx=ctx,projector=Box(active_input_item_id=None,input_speech_started=False))
            return out,emitted
        def event(out,action="drop",reason="silence_or_noise",**extras):
            sess=out._ctx.session
            return producer.overlap_decision_event(sess,
                {"action":action,"reason":reason,"duration_ms":20,
                 "overlap_speech_ms":0,"buffer_audio":False,**extras})
        send=emitter.emit_events
        a,ea=owner("a"); b,eb=owner("b")
        for _ in range(50):
            send(a,[event(a)])
            send(b,[event(b)])
        self.assertEqual(len(ea),1)
        self.assertEqual(len(eb),1)
        self.assertEqual(ea[0].to_realtime()["type"],"overlap.decision")
        self.assertEqual(ea[0].to_realtime()["reason"],"silence_or_noise")
        # Field shape/values from the post-upgrade Playground trace: once
        # speaking has stopped Native retains a cumulative 640 ms counter.
        # No new speech or buffer effect is implied by its nonzero value.
        c,ec=owner("post-speech")
        for _ in range(61):
            send(c,[event(c,overlap_speech_ms=640)])
        self.assertEqual(len(ec),1)
        self.assertEqual(ec[0].to_realtime()["metadata"]["overlap_speech_ms"],640)
        # The actual trace had 14 identical drops, a genuine restore, then
        # another 47. Each uninterrupted span retains its own first notice.
        d,ed=owner("trace-shape")
        for _ in range(14):
            send(d,[event(d,overlap_speech_ms=640)])
        restore=event(d,"listen","semantic_interrupt_restore",
                      response_id="resp",input_item_id="input")
        send(d,[restore])
        for _ in range(47):
            send(d,[event(d,overlap_speech_ms=640)])
        self.assertEqual(len(ed),3)
        self.assertIs(ed[1],restore)
        # Frame/cumulative duration changes alone are progress, not another
        # public decision. Invalid values still cannot be suppressed.
        for extras in ({"overlap_speech_ms":660},
                       {"overlap_speech_ms":660,"duration_ms":40},
                       {"overlap_speech_ms":0,"duration_ms":40}):
            before=len(ed)
            send(d,[event(d,**extras),event(d,**extras)])
            self.assertEqual(len(ed),before)
        for invalid in (-1,False,"640",None,float("inf"),float("nan")):
            before=len(ed)
            send(d,[event(d,overlap_speech_ms=invalid),event(d,overlap_speech_ms=invalid)])
            self.assertEqual(len(ed),before+2)
        # Actual wire-shape from the user's 54-second trace, with a
        # stable synthetic owner: 217 frame decisions, 9 state spans.
        traced, published=owner("passive-trace")
        input_events=[]
        for i, count in enumerate((7,43,4,68,1,60,5,28,1)):
            for frame in range(count):
                row = (event(traced,"listen","policy_listen_only",buffer_audio=True,
                             defer_runtime_append=True,overlap_speech_ms=20*(frame+1))
                       if i%2 else event(traced,overlap_speech_ms=20*frame))
                input_events.append(row)
                send(traced,[row])
        self.assertEqual(len(input_events),217)
        self.assertEqual(len(published),9)
        self.assertEqual([e.reason for e in published],
                         ["silence_or_noise","policy_listen_only"]*4+["silence_or_noise"])
        # Associated passive and unknown flags are not folded into beacons.
        for row in (event(traced,"listen","policy_listen_only",buffer_audio=True,
                          defer_runtime_append=True,input_item_id="input",response_id="resp"),
                    event(traced,"listen","policy_listen_only",buffer_audio=True,
                          defer_runtime_append=False)):
            before=len(published);send(traced,[row,row]);self.assertEqual(len(published),before+2)
        # Preserve ordinary flow-control/ACKs without making each packet a
        # boundary that would reintroduce the original per-frame notice.
        ack=duplex.PlaybackAcknowledged(details={"played_ms":20})
        send(a,[ack,event(a)])
        self.assertIs(ea[-1],ack)
        # A gate may drain and become active again between silent notices.
        a._ctx.session.playback.committed_ms=100
        send(a,[ack])
        a._ctx.session.playback.sent_ms=120
        before=len(ea)
        send(a,[event(a),event(a)])
        self.assertEqual(len(ea),before+1)
        # Real restore, positive barge and explicitly associated listening decisions must NEVER
        # be coalesced, including repeated identical ones.
        for action,reason in (("listen","semantic_interrupt_restore"),
                              ("barge_in","qualified_overlap_speech"),
                              ("listen","policy_listen_only")):
            special=event(a,action,reason,response_id="resp",input_item_id="input")
            before=len(ea)
            send(a,[special,special,event(a),event(a)])
            self.assertEqual(ea[before:before+2],[special,special])
            self.assertEqual(len(ea),before+3)
        # An associated drop or unknown extra field is outside the narrow
        # suppression; all such evidence is preserved even if identical.
        associated=event(a,response_id="resp",input_item_id="input")
        before=len(ea);send(a,[associated,associated]);self.assertEqual(len(ea),before+2)
        send(a,[event(a)])
        for obj,field,value in (
            (a._ctx.session,"active_response_id","new"),
            (a._ctx.session,"active_request_id","new-request"),
            (a._ctx.session,"epoch",2),
            (a._ctx.session,"turn_id",2),
            (a._ctx.session,"config_generation",2),
            (a.projector,"active_input_item_id","input-new"),
            (a.projector,"input_speech_started",True),
            (a._ctx.session.playback,"committed_ms",120)):
            setattr(obj,field,value)
            before=len(ea)
            send(a,[event(a),event(a)])
            self.assertEqual(len(ea),before+1)
        # Actual wire lifecycle boundaries reset the observation, but not
        # the internal decisions, which reached the emitter on all 50 calls.
        for boundary in (wire["InputCleared"](),wire["SpeechStarted"](item_id="input"),
                         duplex.ResponseDone(response={"id":"new","status":"cancelled"})):
            before=len(ea)
            send(a,[boundary,event(a),event(a)])
            self.assertEqual(ea[before],boundary)
            self.assertEqual(len(ea),before+2)
        self.assertEqual(len(eb),1)

    async def test_pinned_projection_uses_text_events_and_keeps_voice_lifecycle(self):
        wire = runpy.run_path(str(self.root/"protocol/realtime/events.py"))
        duplex = exec_module("od_duplex_wire",without_engine_imports(
            (self.root/"protocol/duplex/events.py").read_text()),
            **{k:v for k,v in wire.items() if not k.startswith("__")},
            realtime_events=Box(**wire),REALTIME_ERROR_TYPES_BY_CODE={})
        src = patched((self.root/"engine/duplex/realtime_events.py").read_text(),EVENT_EDITS)
        self.assertEqual(src,patched(src,EVENT_EDITS))
        projector = exec_module("od_realtime_projection",without_engine_imports(src),
            **pinned_audio(self.root),
            **{k:v for k,v in duplex.__dict__.items() if not k.startswith("__")},
            # Only model-independent output events are exercised. Audio codec
            # conversion and VAD are outside this projection-only regression.
            RealtimeInputDefaults=lambda: Box(input_audio_format="pcm16",input_sample_rate_hz=16000,
                                               output_audio_format="pcm16",output_sample_rate_hz=24000),
            # Audio format default construction is evaluated even when the
            # adopted payload already carries explicit audio formats. Only
            # the known PCM fixture is exercised; no codec conversion.
            realtime_audio_format_object=lambda fmt, *, sample_rate_hz: {"type":"audio/pcm", "rate":sample_rate_hz})
        def run(state, rid, modalities):
            opened=projector.project_internal_event(state,{"type":"response.created","response_id":rid,
                                                          "modalities":modalities})
            first=projector.project_internal_event(state,{"type":"response.output_audio.delta","response_id":rid,
                                                        "text":"hello","audio":""})
            done=projector.project_internal_event(state,{"type":"response.output_audio.delta","response_id":rid,
                                                         "text":" world","audio":"","end_of_turn":True})
            return [e.to_realtime() for e in opened+first+done]
        t=run(projector.RealtimeProjectionState("session-a"),"same",["text"])
        v=run(projector.RealtimeProjectionState("session-b"),"same",["text","audio"])
        types=[e["type"] for e in t]
        self.assertEqual(types.count("response.output_text.delta"),2)
        self.assertEqual(types.count("conversation.item.added"),1)
        self.assertNotIn("conversation.item.created",types)
        self.assertNotIn("rate_limits.updated",types)
        self.assertEqual(types.count("response.output_text.done"),1)
        self.assertNotIn("response.output_audio_transcript.delta",types)
        self.assertNotIn("response.output_audio.done",types)
        terminal=next(e for e in t if e["type"]=="response.done")
        self.assertEqual(terminal["response"]["output"][0]["content"][0]["text"],"hello world")
        self.assertEqual(types.count("response.done"),1)
        self.assertEqual(types.count("conversation.item.done"),1)
        # Feed the actual typed wire serialization into the acceptance
        # runner's strict content-part validator, not a hand-built event.
        runner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/realtime-acceptance.py"))
        parts = [e for e in t if e["type"] in ("response.content_part.added", "response.content_part.done")]
        self.assertEqual([e["type"] for e in parts], ["response.content_part.added", "response.content_part.done"])
        self.assertEqual([runner["part_text"](e["part"], lifecycle=True) for e in parts], ["", "hello world"])
        self.assertEqual([e["part"]["type"] for e in parts], ["text", "text"])
        self.assertEqual(runner["terminal_text"](terminal), "hello world")
        for event in t:
            if event["type"] == "response.output_item.done" or (event["type"] == "conversation.item.done" and event["item"].get("role") == "assistant"):
                self.assertEqual(runner["message_text"](event["item"]), "hello world")
        with self.assertRaises(runner["CheckError"]) as rejected:
            runner["part_text"]({"type": "text", "text": "hello world"})
        self.assertEqual(rejected.exception.code, "unexpected_content_part")
        with self.assertRaises(runner["CheckError"]) as rejected:
            runner["part_text"]({"type": "output_text", "text": "hello world"}, lifecycle=True)
        self.assertEqual(rejected.exception.code, "unexpected_content_part")
        voice_parts = [e for e in v if e["type"] in ("response.content_part.added", "response.content_part.done")]
        self.assertEqual([e["part"]["type"] for e in voice_parts], ["audio", "audio"])
        self.assertEqual(voice_parts[-1]["part"]["transcript"], "hello world")
        self.assertEqual([e["delta"] for e in v if e["type"]=="response.output_audio_transcript.delta"],
                         ["hello"," world"])
        self.assertEqual(sum(e["type"]=="response.done" for e in v),1)
        self.assertEqual(sum(e["type"]=="response.output_audio_transcript.done" for e in v),1)

        # Real producer -> actual Gateway wire projector -> full runner turn.
        # No GPU, provider, or handcrafted assistant lifecycle. Only transport
        # and the user's input event are controlled by a deterministic queue.
        gateway = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                                     "console/backend/app/wire_profile.py"))["WireProfile"]()
        state = projector.RealtimeProjectionState("session-c")
        queue = asyncio.Queue()
        async def publish(events):
            for e in events:
                raw = gateway.project(json.dumps(e), e["type"])
                if raw is not None:
                    await queue.put(raw)
        async def send(raw):
            e = json.loads(raw)
            if e["type"] == "conversation.item.create":
                item = {**e["item"], "status":"completed"}
                typed = projector.project_internal_event(state, {"type":"conversation.item.created", "item":item})
                await publish([e.to_realtime() for e in typed])
            elif e["type"] == "response.create":
                await publish(run(state, "response-real-projection", ["text"]))
            else:
                self.fail("unexpected probe request")
        r = Box(budget=runner["Budget"](1, 1), responses=set(), anonymous=lambda value:"anonymous")
        evidence = runner["Evidence"]()
        session = runner["Session"](r, Box(send=send, recv=queue.get), evidence)
        session.session_id = "session-c"
        async with asyncio.timeout(2):
            await session.turn("synthetic probe", "hello world")
        self.assertEqual(r.budget.turns,1)
        self.assertEqual(r.budget.response_creates,1)
        self.assertTrue(evidence.turns[0]["expected_answer_matched"])
        self.assertEqual(evidence.events["response.done"],1)

        # The exact pinned item helper is required because real cancellation
        # includes committed_ms; text parts must not be truncated by audio cursor.
        items=runpy.run_path(str(self.root/"protocol/realtime/items.py"))
        projector.truncate_realtime_item_content=items["truncate_realtime_item_content"]
        # Real Native text cancellation producer -> real Gateway wire -> same
        # C03 parser used by the concurrent socket verifier. This confirms
        # cancelled text snapshots and status_details rather than inventing them.
        from scripts.realtime_acceptance_cancel import Probe
        from console.backend.app.shared_session import SharedSession
        guard=SharedSession()
        state=projector.RealtimeProjectionState("cancel-pinned-session")
        queue=asyncio.Queue()
        async def send_cancel(raw):
            event=json.loads(raw)
            gateway.normalize_upload(event)
            self.assertTrue(guard.upload(event))
            if event["type"]=="conversation.item.create":
                item={**event["item"],"status":"completed"}
                typed=projector.project_internal_event(state,{"type":"conversation.item.created","item":item})
            elif event["type"]=="response.create":
                typed=projector.project_internal_event(state,{"type":"response.created",
                    "response_id":"cancel-pinned-response","modalities":["text"]})
                typed+=projector.project_internal_event(state,{"type":"response.output_audio.delta",
                    "response_id":"cancel-pinned-response","text":"hello","audio":""})
            elif event["type"]=="response.cancel":
                self.assertEqual(event["response_id"],"cancel-pinned-response")
                # Some model text can arrive after the client cancel goes to
                # Gateway but before Native's cancellation fence is applied.
                # Real SharedSession suppresses this delta; the terminal
                # item snapshots still contain the exact generated prefix.
                typed=projector.project_internal_event(state,{"type":"response.output_audio.delta",
                    "response_id":event["response_id"],"text":" world","audio":""})
                typed+=projector.project_internal_event(state,{"type":"audio.cancelled",
                    "response_id":event["response_id"],"reason":"client_cancelled","committed_ms":0})
            else:
                self.fail("unexpected cancellation probe request")
            public=[frame.to_realtime() for frame in typed]
            await publish([e for e in public if guard.download(e)])
        r=Box(budget=runner["Budget"](1,1),responses=set(),anonymous=lambda value:"anonymous")
        evidence=runner["Evidence"]()
        session=runner["Session"](r,Box(send=send_cancel,recv=queue.get),evidence)
        session.session_id="cancel-pinned-session"
        probe=Probe(asyncio.Event())
        async with asyncio.timeout(2):
            task=asyncio.create_task(session.turn("synthetic probe","hello world",probe=probe))
            try:
                await probe.changed.wait()
                self.assertIsNotNone(probe.first_delta)
                probe.cancel_requested=True
                await session.send("response.cancel",response_id=probe.response_id)
                await task
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
        self.assertEqual(probe.terminal_status,"cancelled")
        self.assertTrue(evidence.turns[0]["gateway_guarded_cancel_terminal"])
        self.assertEqual(evidence.events["response.output_text.delta"],1)
        self.assertEqual(evidence.events["response.output_text.done"],0)
        self.assertEqual(evidence.events["response.output_item.done"],0)
        self.assertEqual(evidence.turns[0]["status"],"cancelled")
        self.assertTrue(evidence.turns[0]["expected_answer_matched"])
        self.assertEqual(evidence.events["response.done"],1)

        # Actual Gateway request normalization removes nested turn_detection,
        # and the pinned Native session.created/updated typed producer retains
        # the top-level adopted VAD. Test that exact shape in Session.ready,
        # including the P04 zero-generation configuration and manual voice mode.
        for index, requested in enumerate((
            {"type":"server_vad", "create_response":False, "interrupt_response":False},
            {"type":"semantic_vad", "create_response":True, "interrupt_response":False,
             "candidate_silence_ms":500, "max_silence_ms":1500, "completion_threshold":.5},
            None,
        )):
            g = type(gateway)()
            q = asyncio.Queue()
            nsid = f"vad-session-{index}"
            config = {"type":"realtime", "model":"cascade", "output_modalities":["audio"], "tools":[],
                      "audio":{"input":{"format":{"type":"audio/pcm","rate":16000},"turn_detection":requested},
                               "output":{"format":{"type":"audio/pcm","rate":24000}}},
                      "extra_body":{"auto_response":False}}
            async def send_update(raw):
                event = json.loads(raw)
                self.assertEqual(event["type"],"session.update")
                g.normalize_upload(event)
                adopted = event["session"]
                self.assertIn("turn_detection",adopted)
                self.assertNotIn("turn_detection", adopted["audio"]["input"])
                # The actual Native session producer receives the adopted
                # configuration snapshot. The detector itself is not run.
                native = projector.RealtimeProjectionState(nsid)
                for kind in ("session.created","session.updated"):
                    for typed in projector.project_internal_event(native,{"type":kind,"session":{**adopted,"id":nsid}}):
                        e=typed.to_realtime()
                        projected=g.project(json.dumps(e),e["type"])
                        await q.put(projected)
            ev=runner["Evidence"]()
            reader=runner["Session"](Box(sessions=set()),Box(send=send_update,recv=q.get),ev)
            async with asyncio.timeout(2):
                await reader.ready(session_config=config,expected_modalities=["audio"])
            self.assertEqual(ev.checks["vad_readback_location"],"top_level")
            self.assertEqual(ev.checks["vad_readback_result"],"confirmed")
            self.assertEqual(ev.ready_connections,1)

        # Exercise the real P04 request through the same Gateway policy order
        # as a SDK connection, then feed the exact Native ACK into Session.ready.
        # The two cases differ only in the application's override permission.
        policy_module = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                                          "console/backend/app/session_defaults.py"))
        Policy = policy_module["SessionPolicy"]
        for allowed in (True, False):
            with self.subTest(semantic_default=True, allow_override=allowed):
                g = type(gateway)()
                q = asyncio.Queue()
                nsid = f"p04-policy-{allowed}"
                native = projector.RealtimeProjectionState(nsid)
                defaults = {"overlap_policy":"semantic_interrupt", "allow_override":allowed}
                policy = Policy("cascade", defaults, sdk=True)
                frames = []
                uploads = []
                ev = runner["Evidence"]()
                owner = Box(sessions=set(), args=Box(timeout=2))
                async def send_p04(raw):
                    event = json.loads(raw)
                    kind = event["type"]
                    uploads.append(kind)
                    if kind == "session.update":
                        # Demonstrate the old omission on the actual policy,
                        # independently of the fixed session below.
                        before = json.loads(raw)
                        before["session"].pop("overlap_policy", None)
                        type(g)().normalize_upload(before)
                        Policy("cascade", defaults, sdk=True).apply(before, semantic_route=True)
                        self.assertIs(before["session"]["turn_detection"]["create_response"], True)
                        self.assertEqual(event["session"]["overlap_policy"], "listen_only")
                        g.normalize_upload(event)
                        policy.apply(event, semantic_route=True)
                        adopted = event["session"]
                        self.assertIs(adopted["turn_detection"]["create_response"], not allowed)
                        for ack in ("session.created","session.updated"):
                            for typed in projector.project_internal_event(native,
                                    {"type":ack,"session":{**adopted,"id":nsid}}):
                                row = typed.to_realtime()
                                await q.put(g.project(json.dumps(row),row["type"]))
                    elif kind == "input_audio_buffer.append":
                        self.assertTrue(allowed)
                        g.normalize_upload(event)
                        policy.apply(event, semantic_route=True)
                        frames.append(base64.b64decode(event["audio"],validate=True))
                    elif kind == "input_audio_buffer.clear":
                        await q.put(json.dumps({"type":"input_audio_buffer.cleared"}))
                    elif kind == "session.close":
                        await q.put(json.dumps({"type":"session.closed","reason":"client_close","session_id":nsid}))
                    else:
                        self.fail("unexpected P04 upload: " + kind)
                @asynccontextmanager
                async def session(ev, *, key, session_config, expected_modalities):
                    probe = runner["Session"](owner,Box(send=send_p04,recv=q.get),ev)
                    try:
                        await probe.ready(session_config=session_config,expected_modalities=expected_modalities)
                        yield probe
                    finally:
                        if probe.session_id:
                            await probe.graceful_close()
                probe = Box(voice_keys={},key="fixture",session=session)
                async with asyncio.timeout(5):
                    if allowed:
                        await runner["Runner"].silent_audio_contract(probe,ev)
                        self.assertEqual(frames,[bytes(640)]*50)
                        self.assertTrue(ev.checks["silence_no_response_or_vad"])
                        self.assertTrue(ev.checks["input_buffer_clear_ack"])
                    else:
                        with self.assertRaises(runner["CheckError"]) as rejected:
                            await runner["Runner"].silent_audio_contract(probe,ev)
                        self.assertEqual(rejected.exception.code,"vad_unconfirmed")
                        self.assertTrue(rejected.exception.blocked)
                        self.assertEqual(frames,[])
                    self.assertNotIn("response.create",uploads)
                    self.assertEqual(ev.graceful_close_acks,1)
                    self.assertEqual(ev.checks["vad_readback_fields"]["create_response"],
                                     "confirmed" if allowed else "mismatch")



    async def test_actual_silent_append_branch_keeps_vad_commit_without_public_spam(self):
        source=(self.root/"engine/duplex/session/runner.py").read_text()
        # On a pristine upstream checkout, compose the relevant managed ASR
        # hook before the wire patch, just as the real Docker/CI pipeline does.
        # On the CI-patched checkout, execute the already-installed hook.
        pre_roll_edit, = [pair for pair in MANAGED_RUNNER_EDITS
                          if "if not overlap_policy.is_vision_follow_observation(" in pair[0]]
        if pre_roll_edit[0] in source:
            source=patched(source,[pre_roll_edit])
        source=patched(source,RUNNER_EDITS)
        self.assertEqual(source,patched(source,RUNNER_EDITS))
        tree=ast.parse(source)
        branches=[n for n in ast.walk(tree) if isinstance(n,ast.If)
                  and ast.unparse(n.test)=="not auto_responds and (not overlap_policy.input_looks_like_speech(self.session, event, payload))"]
        self.assertEqual(len(branches),1)
        branch=branches[0]
        # Execute precisely the pinned, patched append branch in isolation.
        branch.orelse=[]
        wrapper=ast.parse("async def append(self,session,model_state,event,payload,vad_result,auto_responds): pass")
        wrapper.body[0].body=[branch]
        restore = Mock()
        module=exec_module("od_silent_append",wrapper,overlap_policy=Box(
            input_looks_like_speech=lambda *_:False, is_vision_follow_observation=lambda *a, **kw:False),
            video_only=False, projector=None, buffer_flags=(), _restore_buffer_flags=restore)
        runner=Box(session=Box(),emit=Mock(),_maybe_commit_vad_turn=AsyncMock())
        session=Box(capabilities=Box(allows_video_without_audio=lambda:False))
        prefix=Mock()
        model_state=Box(audio_buffer=Box(note_dropped_prefix=prefix))
        for _ in range(50):
            await module.append(runner,session,model_state,{}, {},None,False)
        runner.emit.assert_not_called()
        self.assertEqual(runner._maybe_commit_vad_turn.await_count,50)
        # Suppressing redundant wire notices must not suppress the managed
        # streaming ASR pre-onset audio hook or any VAD commit opportunity.
        self.assertEqual(restore.call_count,50)
        self.assertEqual(prefix.call_count,50)
        prefix.assert_called_with(runner,{},None)
        # A local ASR buffer without a managed callback must also work.
        local_state=Box(audio_buffer=Box())
        await module.append(runner,session,local_state,{}, {},None,False)
        self.assertEqual(prefix.call_count,50)
        self.assertEqual(runner._maybe_commit_vad_turn.await_count,51)
        runner.emit.assert_not_called()
        # Separate explicit empty commit remains a distinct terminal notice.
        names={"_commit_silent_input", "_discard_buffered_input", "_acknowledge_empty_commit",
               "_emit_silence_or_noise_listen"}
        methods=[n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name in names]
        commit=exec_module("od_silent_commit",ast.Module(body=methods,type_ignores=[]))
        for name in names:
            setattr(runner, name, getattr(commit, name).__get__(runner))
        runner.session=Box(session_id="s",epoch=1,turn_id=7,release_buffered_input_bytes=Mock())
        runner.model_state=Box(audio_buffer=Box(clear=Mock()),clear_committed_audio=Mock())
        commit._commit_silent_input(runner,event_id="evt")
        events=[call.args[0] for call in runner.emit.call_args_list]
        self.assertEqual([event["type"] for event in events],["input.committed","response.listen"])
        self.assertTrue(events[0]["no_response"])
        self.assertEqual(events[0]["realtime_event_id"],"evt")
        self.assertEqual(events[1]["reason"],"silence_or_noise")


if __name__ == "__main__":
    unittest.main()
