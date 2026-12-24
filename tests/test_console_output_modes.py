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
        keys = ("tts_speaker", "tts_language", "tts_instruct")
        namespace = {"TTS_FIELD":"tts_proof", "TTS_WIRE_PARAMETERS":"tts_wire",
                     "ROUTE_FIELD":"llm_proof", "ASR_FIELD":"asr_proof",
                     "ASR_INFO":"asr", "ROUTE_INFO":"llm", "TTS_INFO":"tts",
                     "SEMANTIC_FIELD":"semantic", "SEMANTIC_RUNTIME":"semantic_state",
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

    def test_text_request_finishes_at_llm_without_tts_and_prior_audio_request_is_unchanged(self):
        path = (Path(__file__).resolve().parents[1]
                / "plugins/omniduplex_native/cascade.py")
        module = ast.parse(path.read_text())
        cls = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == "CascadeDuplexPlugin")
        names = {"plan_partial_stage_output", "decide_output", "prewarms_downstream_stages"}
        nodes = [node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name in names]
        output = "still generating coherent text"
        seen = []
        namespace = {"output_text": lambda value: value.text, "speech_prefix": lambda text: text,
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
                self.assertEqual(seen.pop(), "api_tts" if remote else "native_tts")
                self.assertEqual(seen, [])
