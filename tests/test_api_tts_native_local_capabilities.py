"""CPU regression: model-specific Native CustomVoice capability, actual config path."""
import ast
from pathlib import Path
from types import SimpleNamespace as Box
import unittest

from omniduplex_native.api_tts_profile import (
    local_tts_supports_instructions, parameter_rules, resolve_parameters, voice_profile,
)

SMALL = "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"
LARGE = "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
SOURCE = Path(__file__).resolve().parents[1] / "plugins/omniduplex_native/cascade.py"


def method(name):
    cls = next(node for node in ast.parse(SOURCE.read_text()).body
               if isinstance(node, ast.ClassDef) and node.name == "CascadeDuplexPlugin")
    return next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == name)


class NativeLocalTTS(unittest.TestCase):
    def test_catalog_uses_exact_model_capabilities_and_preserves_api(self):
        small = voice_profile("native_qwen3_tts", SMALL)
        large = voice_profile("native_qwen3_tts", LARGE)
        self.assertEqual(small["voices"], large["voices"])
        self.assertEqual(len(small["voices"]), 9)
        self.assertEqual(small["default_voice"], large["default_voice"])
        self.assertEqual(parameter_rules("native_qwen3_tts", SMALL), {"language": parameter_rules("native_qwen3_tts", LARGE)["language"]})
        self.assertFalse(local_tts_supports_instructions(SMALL))
        self.assertTrue(local_tts_supports_instructions(LARGE))
        self.assertEqual(voice_profile("vllm", SMALL), {})  # old generic API contract
        self.assertEqual(voice_profile("vllm", LARGE), large)
        self.assertEqual(resolve_parameters("vllm", SMALL, "vivian", {"instructions": "style"})["instructions"], "style")
        with self.assertRaisesRegex(ValueError, "Unsupported TTS parameter"):
            resolve_parameters("native_qwen3_tts", SMALL, "vivian", {"instructions": "style"})

    def test_resolved_talker_and_actual_runtime_update_reject_only_unsupported_local_style(self):
        # Execute the actual methods with deterministic resolved stages and no
        # GPU/vLLM imports. The working provider transport remains unchanged.
        class Base:
            def configure_resolved_stages(self, stages, *, local_full_pipeline):
                pass
        cfg_method = method("configure_resolved_stages")
        runtime_method = method("runtime_config_for_update")
        cls = ast.ClassDef(name="Fixture", bases=[ast.Name(id="Base", ctx=ast.Load())],
                           keywords=[], body=[cfg_method, runtime_method], decorator_list=[])
        tree = ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[]))
        names = {"Base": Base, "local_tts_supports_instructions":local_tts_supports_instructions,
                 "parameter_rules":parameter_rules, "voice_profile":voice_profile,
                 "TTS_FIELD":"tts_proof", "TTS_WIRE_PARAMETERS":"tts_wire", "ROUTE_FIELD":"llm_proof",
                 "ASR_FIELD":"asr_proof", "IO_PROOF":"io_proof", "ASR_INFO":"asr", "TTS_INFO":"tts",
                 "LOCAL_ASR_PROOF":"local_asr_proof", "LOCAL_ASR_PARAMETERS":"local_asr_parameters",
                 "SEMANTIC_FIELD":"semantic", "SEMANTIC_RUNTIME":"semantic_state", "TEXT_POLICY":"typed",
                 "METADATA_ID":"output_id", "CONSOLE_OUTPUT_RUNTIME":"hot", "TTS_KEYS":("tts_speaker","tts_language","tts_instruct"),
                 "DEFAULT_PROMPT":"default prompt", "api_stage_enabled":lambda _:True,
                 "shared":lambda _:True, "DuplexRuntimeConfigError":ValueError}
        exec(compile(tree, str(SOURCE), "exec"), names)
        plugin = names["Fixture"]()
        plugin.llm, plugin.judge, plugin.api_tts_stage = 2, 1, 5
        plugin.api_asr = plugin.streaming_asr = False
        plugin.data_plane = Box()
        plugin.validate_client_extra_body = lambda _:None
        for model in (SMALL, LARGE):
            stages = [Box(stage_id=2,model_config=Box(model="llm"),scheduler_config=Box(max_model_len=4096)),
                      Box(stage_id=3,model_config=Box(model=model))]
            plugin.configure_resolved_stages(stages, local_full_pipeline=True)
            self.assertEqual(plugin.local_tts_model, model)
            self.assertEqual(plugin.tts_default_language, "Chinese")
            self.assertEqual(plugin.tts_default_instruct, "")
            for text in ("", " ", "Read softly"):
                config = Box(extra_body={"tts_instruct":text,"tts_language":"English","tts_speaker":"ryan"}, instructions=None, voice=None)
                if model == SMALL and text.strip():
                    with self.assertRaisesRegex(ValueError, "tts_instruct is unsupported"):
                        plugin.runtime_config_for_update(config, {})
                    config.extra_body.pop("tts_instruct")
                    # Legacy persisted instructions are not silently discarded
                    # by an unrelated session update either.
                    with self.assertRaisesRegex(ValueError, "tts_instruct is unsupported"):
                        plugin.runtime_config_for_update(config, {"tts_instruct":text})
                    config.extra_body["tts_instruct"] = text
                else:
                    updated = plugin.runtime_config_for_update(config, {})
                    self.assertEqual(updated["tts_instruct"], text)
                    self.assertEqual(updated["tts_language"], "English")
                    self.assertEqual(updated["tts_speaker"], "ryan")
                # A signed API route has model-scoped parameters and does not
                # execute the local Talker. Do not restrict its old settings.
                updated = plugin.runtime_config_for_update(config, {"tts":object()})
                self.assertEqual(updated["tts_instruct"], text)


if __name__ == "__main__":
    unittest.main()
