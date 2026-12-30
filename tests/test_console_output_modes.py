"""CPU-only check of the actual Cascade response routing methods."""
import ast
from itertools import product
from pathlib import Path
from types import SimpleNamespace as Box
import unittest


class AdoptedTurn(unittest.TestCase):
    def test_actual_detector_values_not_echo(self):
        from omniduplex_native.patch_console_output_modes import adopted_turn, TURN_ACK, RUNTIME
        for mode in ("server_vad", "semantic_vad"):
            config = Box(type=mode, silence_duration_ms=640)
            detector = Box(config=config, _vad=Box(config=Box(silence_duration_ms=640)),
                           _candidate_silence_ms=640, _max_silence_ms=1500, _completion_threshold=.65)
            control = Box(_ctx=Box(session=Box(runtime_config={RUNTIME: True})), _config=config, _detector=detector)
            public = {}
            adopted_turn(control, public)
            self.assertEqual(public[TURN_ACK], {"type": mode, **(
                {"silence_duration_ms": 640} if mode == "server_vad" else
                {"candidate_silence_ms": 640, "max_silence_ms": 1500, "completion_threshold": .65})})
            detector._vad.config.silence_duration_ms = 500
            public = {}
            adopted_turn(control, public)
            self.assertNotIn(TURN_ACK, public)
            detector._vad.config.silence_duration_ms = 640
            control._ctx.session.runtime_config = {}
            adopted_turn(control, public)
            self.assertNotIn(TURN_ACK, public)
            control._ctx.session.runtime_config = {RUNTIME: True}
            control._detector = None
            adopted_turn(control, public)
            self.assertNotIn(TURN_ACK, public)


class PinnedPlaygroundOpen(unittest.IsolatedAsyncioTestCase):
    async def test_first_session_update_projects_actual_open_detector(self):
        """Execute the pinned open path, not a synthetic session.updated ACK.

        Use the patched detector-config classes, actual SessionControl setup,
        runner.start, Realtime projector and typed event wire renderer. Only
        heavyweight model/audio storage and the mailbox worker are stubbed.
        """
        import asyncio
        from collections.abc import Mapping
        from dataclasses import dataclass
        import os
        import runpy
        import sys
        from types import ModuleType
        from typing import cast
        from unittest.mock import Mock, patch
        from importlib.util import find_spec
        from omniduplex_native.patch_console_output_modes import TURN_ACK, RUNTIME, ACK, OUTPUT_ONLY

        root = os.environ.get("OMNI_CONSOLE_PINNED_SOURCE")
        if not root:
            spec = find_spec("vllm_omni")
            if spec is None or not spec.origin:
                self.skipTest("pinned Native package not installed")
            root = str(Path(spec.origin).parent)
        root = Path(root)

        def module(path):
            return ast.parse((root / path).read_text())

        def top(tree, name):
            matches = [n for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef)) and n.name == name]
            self.assertEqual(len(matches), 1, name)
            return matches[0]

        def methods(tree, cls, *names):
            body = top(tree, cls)
            body.body = [n for n in body.body if isinstance(n, ast.FunctionDef) and n.name in names]
            self.assertEqual(len(body.body), len(names), (cls, names))
            # The extracted class has no heavyweight upstream base.
            body.bases, body.keywords, body.decorator_list = [], [], []
            return body

        def execute(name, nodes, **scope):
            m = ModuleType(name)
            m.__dict__.update(scope)
            future = ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)
            tree = ast.fix_missing_locations(ast.Module(body=[future, *nodes], type_ignores=[]))
            with patch.dict(sys.modules, {name:m}):
                exec(compile(tree, "<pinned " + name + ">", "exec"), m.__dict__)
            return m.__dict__

        detector_src = module("engine/duplex/turn_detection.py")
        constants = [n for n in detector_src.body if isinstance(n, ast.Assign) and
                     any(isinstance(t, ast.Name) and t.id in {
                         "SEMANTIC_VAD_CANDIDATE_SILENCE_MS", "SEMANTIC_VAD_MAX_SILENCE_MS",
                         "SEMANTIC_VAD_COMPLETION_THRESHOLD"} for t in n.targets)]
        self.assertEqual(len(constants), 3)
        fail_init = False

        def vad(config, **kwargs):
            if fail_init:
                raise RuntimeError("simulated detector construction failure")
            return Box(config=config)

        detector = execute("od_pinned_detectors", [
            *constants, top(detector_src, "TurnDetectionConfig"),
            methods(detector_src, "ServerTurnDetector", "__init__"),
            methods(detector_src, "SemanticTurnDetector", "__init__", "_clear_turn"),
        ], dataclass=dataclass, cast=cast, Mapping=Mapping,
           SileroStreamingVAD=vad, SileroVADConfig=Box, _TurnAudio=object)

        control = execute("od_pinned_control", [methods(
            module("engine/duplex/session/control.py"), "SessionControl",
            "init_turn_detection", "_vad_backend_provider", "_semantic_vad_backend_provider", "_semantic_vad_unsupported",
        )], TurnDetectionConfig=detector["TurnDetectionConfig"], logger=Mock(),
           session_auto_responds=lambda *_: False)["SessionControl"]

        # The real typed event serializers keep the arbitrary session mapping,
        # including the proof attached after the live detector is installed.
        wire = runpy.run_path(str(root / "protocol/realtime/events.py"))
        created = execute("od_pinned_created", [top(module("protocol/duplex/events.py"), "SessionCreated")],
                          dataclass=dataclass, realtime_events=Box(SessionCreated=wire["SessionCreated"]))["SessionCreated"]
        proj_src = module("engine/duplex/realtime_events.py")
        projector = execute("od_pinned_projection", [
            top(proj_src, n) for n in ("_str_or_none", "realtime_session_payload", "project_internal_event", "_project")
        ], Mapping=Mapping, cast=cast, SessionCreated=created, SessionUpdated=wire["SessionUpdated"],
           realtime_audio_format_object=lambda *_args, **_kw: {"type":"audio/pcm"})

        def projection(**kw):
            return Box(**kw, input_audio_format="pcm16", output_audio_format="pcm16",
                       input_sample_rate_hz=16000, output_sample_rate_hz=24000)

        runner_cls = execute("od_pinned_runner", [methods(
            module("engine/duplex/session/runner.py"), "DuplexSessionRunner", "start"
        )], asyncio=asyncio, Mapping=Mapping, LoopTimerScheduler=lambda loop:loop,
           RealtimeProjectionState=projection,
           DuplexPlaybackCommitPolicy=Box(ACK_ONLY=Box(value="ack_only")))["DuplexSessionRunner"]

        # Actual Cascade sampling configuration and capture; only the stage
        # port's defaults are simulated. API LLM and ASR routes are independent.
        class Sampling:
            def __init__(self, temperature):
                self.temperature = temperature
            def clone(self):
                return Sampling(self.temperature)

        temperature_field = "_omniduplex_local_temperature_readback"
        cascade_src = ast.parse((Path(__file__).resolve().parents[1] /
                                "plugins/omniduplex_native/cascade.py").read_text())
        sampling_cls = execute("od_pinned_sampling", [methods(
            cascade_src, "CascadeDuplexPlugin", "configure_sampling_params",
            "capture_session_sampling",
        )], SamplingParams=Sampling,
           RequestOutputKind=Box(DELTA="delta", CUMULATIVE="cumulative", FINAL_ONLY="final"),
           LOCAL_ASR_PARAMETERS="local_asr_parameters", ASR_INFO="api_asr_info",
           LOCAL_TEMPERATURE_READBACK=temperature_field,
           use_api=lambda config: config.get("managed_llm", False))["CascadeDuplexPlugin"]

        from omniduplex_native.patch_public_session import EDITS
        readback_source = EDITS["engine/duplex/session/engine_session.py"][-1][1]
        def public_snapshot(session, metadata, capable):
            payload = {"id":session.session_id, "metadata":metadata,
                       "modalities":["text","audio"], ACK:capable, OUTPUT_ONLY:capable}
            return readback(session, payload)
        readback_scope = {}
        exec("def readback(self, payload):\n" + readback_source, readback_scope)
        readback = readback_scope["readback"]

        async def worker():
            return

        cases = (
            {"type": "server_vad", "silence_duration_ms": 640},
            {"type": "semantic_vad", "candidate_silence_ms": 300, "max_silence_ms": 900, "completion_threshold": .5},
            {"type": "semantic_vad", "candidate_silence_ms": 500, "max_silence_ms": 1500, "completion_threshold": .5},
            {"type": "semantic_vad", "candidate_silence_ms": 1000, "max_silence_ms": 3000, "completion_threshold": .5},
            {"type": "semantic_vad", "candidate_silence_ms": 723, "max_silence_ms": 2140, "completion_threshold": .65},
        )
        for requested, route, failure, capable, managed_llm in product(cases, ("local", "managed-api"), (False, True), (True, False), (False, True)):
            with self.subTest(requested=requested, route=route, failure=failure, capable=capable, managed_llm=managed_llm):
                fail_init = failure
                metadata = {"omniduplex_console_output_id":"pg-fixture"}
                extra = {"realtime_turn_detection":dict(requested, create_response=True, interrupt_response=False),
                         "realtime_metadata":metadata}
                session = Box(session_id="fixture", config=Box(model="native", extra_body=extra),
                              capabilities=Box(), runtime_config={RUNTIME: capable, "asr_route":route,
                                                                   "managed_llm":managed_llm, "temperature":None})
                session.as_public_dict = lambda: public_snapshot(session, metadata, capable)
                session.replace_runtime_config = lambda value: setattr(session, "runtime_config", value)
                c = control()
                c._ctx = Box(session=session, manager=Box())
                c._config, c._detector = None, None
                runner = runner_cls()
                runner.session, runner.control = session,c
                runner.plugin = sampling_cls()
                runner.plugin.llm, runner.plugin.codec = 2, 4
                runner.plugin.api_tts_stage, runner.plugin.incremental_tts = None, False
                defaults = (Sampling(.1), Sampling(.2), Sampling(.63))
                runner.stage_port = Box(sampling_defaults=lambda: defaults)
                # Exercise the installed start() hook, before any append or
                # later session.update. The real managed buffer lifecycle is
                # independently tested in test_managed_streaming_asr_head.
                prepare = Mock()
                audio_buffer = Box(schedule_preconnect=prepare) if route == "managed-api" else Box()
                runner.model_state = c._ctx.model_state = Box(audio_buffer=audio_buffer)
                runner.tool_calls, runner.out = Box(set_scheduler=Mock()),Box(projector=None)
                runner._run = worker
                events=[]
                def emit(internal):
                    # Verify it is scheduled before readiness is returned.
                    if route == "managed-api" and not failure:
                        prepare.assert_called_once_with(runner)
                    else:
                        prepare.assert_not_called()
                    events.extend(e.to_realtime() for e in projector["project_internal_event"](runner.out.projector, internal))
                runner.emit = emit
                runner.start()
                await runner._worker
                self.assertEqual([e["type"] for e in events], ["session.created","session.updated"])
                for e in events:
                    snapshot = e["session"]
                    self.assertEqual(snapshot["metadata"], metadata)
                    if managed_llm:
                        self.assertNotIn("temperature", snapshot)
                    else:
                        self.assertEqual(snapshot["temperature"], .63)
                    self.assertIsNone(session.runtime_config["temperature"])
                    self.assertEqual(defaults[2].temperature, .63)
                    if capable and not failure:
                        self.assertEqual(snapshot[TURN_ACK], requested)
                        self.assertIsNotNone(c._detector)
                    else:
                        self.assertNotIn(TURN_ACK, snapshot)
                        if failure:
                            self.assertIsNone(c._detector)
                self.assertFalse(runner.out.projector.initial_session_update)


class CascadeOutputRoute(unittest.TestCase):
    def test_hot_ack_preserves_admitted_routes_and_only_enables_supported_cascade(self):
        path = (Path(__file__).resolve().parents[1]
                / "plugins/omniduplex_native/cascade.py")
        cls = next(node for node in ast.parse(path.read_text()).body
                   if isinstance(node, ast.ClassDef) and node.name == "CascadeDuplexPlugin")
        method = next(node for node in cls.body if isinstance(node, ast.FunctionDef)
                      and node.name == "runtime_config_for_update")
        # Compile the plugin's actual update code without importing vLLM/GPU.
        # Route admission is tested by the project's separate transport tests.
        from omniduplex_native.stage_io import FIELD as IO_PROOF, ENABLED as IO_ENABLED, DOMAIN, proof_update
        from omniduplex_native import local_asr_parameters as local_asr
        import base64
        import hashlib
        import hmac
        import json
        import time

        proof_secret = "fixture-stage-io-signing-key-only"
        claims = {"exp": int(time.time()) + 60, "nonce": "a" * 32}
        encoded = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        signature = hmac.new(proof_secret.encode(), DOMAIN + encoded.encode(), hashlib.sha256).hexdigest()
        proof = "odr1_" + encoded + "." + signature
        keys = ("tts_speaker", "tts_language", "tts_instruct")
        namespace = {"TTS_FIELD":"tts_proof", "TTS_WIRE_PARAMETERS":"tts_wire",
                     "ROUTE_FIELD":"llm_proof", "ASR_FIELD":"asr_proof",
                     "IO_PROOF":IO_PROOF, "proof_update":proof_update, "signing_key":lambda:proof_secret,
                     "ASR_INFO":"asr", "ROUTE_INFO":"llm", "TTS_INFO":"tts",
                     "LOCAL_ASR_PROOF":local_asr.PROOF, "LOCAL_ASR_PARAMETERS":local_asr.PARAMETERS,
                     "local_asr_update":local_asr.update,
                     "SEMANTIC_FIELD":"semantic", "SEMANTIC_RUNTIME":"semantic_state", "TEXT_POLICY":"typed",
                     "METADATA_ID":"output_id", "CONSOLE_OUTPUT_RUNTIME":"hot",
                     "TTS_KEYS":keys, "DEFAULT_PROMPT":"default prompt",
                     "api_stage_enabled":lambda _:False, "shared":lambda _:True,
                     "DuplexRuntimeConfigError":ValueError,
                     "resolve_judge_config":lambda stage: stage,
                     "JudgeSpec":Box(for_model_config=lambda _:Box(format="chat_yes_no"))}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), namespace)
        update = namespace["runtime_config_for_update"]
        config = Box(extra_body={"realtime_metadata":{"output_id":"fixture"}}, instructions=None, voice=None)
        plugin = Box(llm=2, streaming_asr=False, tts_default_voice="Vivian",
                     tts_default_language="Chinese", tts_default_instruct="",
                     validate_client_extra_body=lambda _:None, semantic_judge_stage=None)
        for use_asr, use_llm, use_tts in product((False, True), repeat=3):
            with self.subTest(asr=use_asr, llm=use_llm, tts=use_tts):
                admitted = {name:object() for name, on in
                            (("asr",use_asr),("llm",use_llm),("tts",use_tts)) if on}
                if use_tts:
                    admitted["tts_parameters"] = {"voice":"temporary", "speed_ratio":1.1}
                admitted.update(zip(keys, ("Serena", "Chinese", "Read softly")))
                updated = update(plugin, config, admitted)
                self.assertTrue(updated["hot"])
                for key, value in admitted.items():
                    self.assertIs(updated[key], value)
                self.assertNotIn("hot", admitted)
                self.assertNotIn(IO_ENABLED, updated)
        # Execute the real authorization path in the same actual config code.
        validated = []
        plugin.validate_client_extra_body = lambda extra: validated.append(dict(extra))
        config.extra_body[IO_PROOF] = proof
        admitted = update(plugin, config, {})
        self.assertTrue(admitted[IO_ENABLED])
        self.assertNotIn(IO_PROOF, validated[-1])
        config.extra_body[IO_PROOF] = proof + "bad"
        with self.assertRaisesRegex(ValueError, "Invalid private stage observation authorization"):
            update(plugin, config, {})
        config.extra_body.pop(IO_PROOF)
        self.assertTrue(update(plugin, config, admitted)[IO_ENABLED])
        # Verify the actual runtime method consumes a server-signed local
        # Stage 0 proof and keeps it separate from API ASR selection.
        plugin.local_asr_model = local_asr.MODEL
        local_claims = {"route":"local_asr","connection_ref":"asr:local","model_id":local_asr.MODEL,
                        "exp":int(time.time())+60,"nonce":"e"*32,"parameters":{"temperature":0.2,"max_tokens":512}}
        encoded = base64.urlsafe_b64encode(json.dumps(local_claims).encode()).decode().rstrip("=")
        signature = hmac.new(proof_secret.encode(), local_asr.DOMAIN+encoded.encode(), hashlib.sha256).hexdigest()
        config.extra_body[local_asr.PROOF] = "odr1_"+encoded+"."+signature
        with_local = update(plugin, config, {})
        self.assertEqual(with_local[local_asr.PARAMETERS], local_claims["parameters"])
        self.assertNotIn(local_asr.PROOF, validated[-1])
        with self.assertRaisesRegex(ValueError, "Local ASR options require local ASR"):
            update(plugin, config, {"asr":object()})
        config.extra_body.pop(local_asr.PROOF)
        self.assertEqual(update(plugin, config, with_local)[local_asr.PARAMETERS], local_claims["parameters"])
        plugin.streaming_asr = True
        self.assertNotIn("hot", update(plugin, config, {"hot":True}))
        plugin.streaming_asr = False
        config.extra_body = {}
        self.assertNotIn("hot", update(plugin, config, {"hot":True}))
        config.extra_body = {"realtime_metadata":{"output_id":"fixture"}, "semantic":True,
                             "realtime_turn_detection":{"type":"semantic_vad", "create_response":True}}
        config.overlap_policy, config.playback_commit_policy = "listen_only", "ack_only"
        config.resolved_modalities = ["text", "audio"]
        with self.assertRaisesRegex(ValueError, "Semantic interrupt is unavailable"):
            update(plugin, config, {"hot":True})
        plugin.semantic_judge_stage, plugin.semantic_judge_spec = object(), None
        negotiated = update(plugin, config, {})
        self.assertTrue(negotiated["hot"])
        self.assertTrue(negotiated["semantic_state"])
        config.resolved_modalities = ["text"]
        negotiated = update(plugin, config, {})
        self.assertTrue(negotiated["hot"])
        self.assertTrue(negotiated["semantic_state"])
        config.extra_body.pop("realtime_metadata")
        with self.assertRaisesRegex(ValueError, "Semantic interrupt is unavailable"):
            update(plugin, config, {})
        config.extra_body["realtime_metadata"] = {"output_id":"fixture"}
        plugin.streaming_asr = True
        with self.assertRaisesRegex(ValueError, "Semantic interrupt is unavailable"):
            update(plugin, config, {})

        # Typed sessions negotiate the Judge independently of voice VAD.
        config.extra_body = {"typed":"semantic_interrupt", "realtime_turn_detection":None}
        with self.assertRaisesRegex(ValueError, "Semantic interrupt is unavailable"):
            update(plugin, config, {})
        plugin.streaming_asr = False
        plugin.semantic_judge_spec = None
        result = update(plugin, config, {})
        self.assertEqual(result["typed"], "semantic_interrupt")
        self.assertIsNotNone(plugin.semantic_judge_spec)
        self.assertNotIn("semantic_state", result)
        for invalid in ({"semantic":True}, {"typed":"other"}, {"realtime_turn_detection":{}}):
            config.extra_body = {"typed":"semantic_interrupt", **invalid}
            with self.assertRaisesRegex(ValueError, "Invalid text overlap policy"):
                update(plugin, config, {})

    def test_text_request_finishes_at_llm_without_tts_and_prior_audio_request_is_unchanged(self):
        path = (Path(__file__).resolve().parents[1]
                / "plugins/omniduplex_native/cascade.py")
        module = ast.parse(path.read_text())
        cls = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == "CascadeDuplexPlugin")
        names = {"plan_partial_stage_output", "decide_output", "prewarms_downstream_stages"}
        nodes = [node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name in names]
        output = "still generating coherent text"
        seen = []
        from omniduplex_native.tts_text import spoken_text
        namespace = {"output_text": lambda value: value.text, "speech_prefix": lambda text: text,
                     "spoken_text": spoken_text,
                     "DuplexOutputAction": Box(DIRECT_RESPONSE="direct"),
                     "DuplexOutputDecision": lambda **kwargs: Box(**kwargs),
                     "plan_tts": lambda *args, **kwargs: seen.append("native_tts"),
                     "plan_api_tts": lambda *args, **kwargs: seen.append("api_tts")}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
        for remote in (False, True):
            with self.subTest(tts="api" if remote else "native"):
                old = Box(modalities=("text", "audio"), tools=[], tts_configuration={"route": "fixture"} if remote else {})
                new = Box(modalities=("text",), tools=[], tts_configuration=old.tts_configuration)
                plugin = Box(llm=2, judge=1, api_tts_stage=5 if remote else None,
                             data_plane=Box(requests={"old": old, "new": new}), incremental_tts=True)
                for request_id in ("old", "new"):
                    request_output = Box(request_id=request_id, text=output)
                    decision = namespace["decide_output"](plugin, stage_id=2, final_stage_id=5,
                                                           segment_finished=True, segment_token_ids=(),
                                                           segment_output_metadata={}, output=request_output)
                    namespace["plan_partial_stage_output"](
                        plugin, None, 2, None, request_output, Box(request_id=request_id, final_stage_id=5),
                    )
                    if request_id == "new":
                        self.assertEqual(decision.action, "direct")
                        self.assertFalse(namespace["prewarms_downstream_stages"](plugin, request_id))
                    else:
                        self.assertIsNone(decision)
                silent = namespace["decide_output"](
                    plugin, stage_id=2, final_stage_id=5, segment_finished=True,
                    segment_token_ids=(), segment_output_metadata={},
                    output=Box(request_id="old", text="🌳☕"))
                self.assertEqual(silent.action, "direct")
                self.assertEqual(seen.pop(), "api_tts" if remote else "native_tts")
                self.assertEqual(seen, [])
