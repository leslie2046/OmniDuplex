"""GPU-free checks of the patched AURA runtime, executed during image build."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from vllm.sampling_params import SamplingParams
from vllm_omni.engine.duplex.config import DuplexSessionConfig
from vllm_omni.engine.duplex.contracts import DuplexOutputAction
from vllm_omni.engine.duplex.plugin import DuplexRuntimeConfigError
from vllm_omni.engine.duplex.session import helpers
from vllm_omni.model_executor.models.aura_omni.duplex.plugin import AuraDuplexPlugin
from vllm_omni.model_executor.models.aura_omni.duplex.data_plane import _RequestState
from vllm_omni.model_executor.models.aura_omni.two_token_logits import AuraTwoTokenLogitsProcessor
from omniduplex_native.aura_options import trim_history, validated_options


class AuraOptionsTest(unittest.TestCase):
    def test_sampling_only_aura_and_preserves_control_stops(self):
        plugin = AuraDuplexPlugin(Mock())
        config = DuplexSessionConfig(modalities=["text"], temperature=0.3, max_tokens=256,
            extra_body={"top_p": 0.9, "top_k": 20, "min_p": 0.05,
                        "presence_penalty": 0, "repetition_penalty": 1,
                        "aura_history_turns": 0})
        runtime = asyncio.run(plugin.prepare_runtime_config(config, model_config=None))
        self.assertFalse(runtime["aura_audio_output"])
        self.assertEqual(runtime["aura_history_turns"], 0)
        defaults = (SamplingParams(temperature=0.0, max_tokens=64),
                    SamplingParams(temperature=0.2, max_tokens=1025, stop_token_ids=[248070, 248046]),
                    SamplingParams(temperature=0.5, max_tokens=128),
                    SamplingParams(temperature=0.0, max_tokens=128))
        params = plugin.configure_sampling_params(runtime_config=runtime, defaults=defaults)
        self.assertEqual(params[1].temperature, 0.3)
        self.assertEqual(params[1].max_tokens, 256)
        self.assertEqual(params[1].top_p, 0.9)
        self.assertEqual(params[1].top_k, 20)
        self.assertEqual(params[1].min_p, 0.05)
        self.assertIn(248070, params[1].stop_token_ids)
        self.assertNotIn(248077, params[1].stop_token_ids)
        self.assertEqual(params[1].extra_args["aura_mode"], "streaming")
        AuraTwoTokenLogitsProcessor.validate_params(params[1])
        self.assertEqual(params[0].max_tokens, defaults[0].max_tokens)
        self.assertEqual(params[2].temperature, defaults[2].temperature)
        self.assertEqual(defaults[1].temperature, 0.2)

    def test_invalid_options(self):
        for extra in ({"presence_penalty": 0.1}, {"repetition_penalty": 1.1},
                      {"aura_history_turns": -1}, {"aura_history_turns": True},
                      {"top_k": 0}, {"top_p": 0}, {"min_p": 2}):
            with self.assertRaises(DuplexRuntimeConfigError):
                validated_options(DuplexSessionConfig(extra_body=extra))

    def test_text_only_direct_response_and_no_partial_tts(self):
        plugin = AuraDuplexPlugin(Mock())
        plugin.data_plane._requests["text"] = _RequestState(audio_output=False)
        plugin.data_plane._requests["audio"] = _RequestState(audio_output=True)
        self.assertFalse(plugin.prewarms_downstream_stages("text"))
        self.assertTrue(plugin.prewarms_downstream_stages("audio"))
        req = SimpleNamespace(request_id="text")
        self.assertIsNone(plugin.plan_partial_stage_output(None, 1, 0, None, req))
        for request_id in ("text", "audio"):
            output = SimpleNamespace(request_id=request_id,
                                     outputs=[SimpleNamespace(text="hello", token_ids=[123])])
            decision = plugin.decide_output(stage_id=1, final_stage_id=3, segment_finished=True,
                segment_token_ids=(123,), segment_output_metadata={}, output=output)
            if request_id == "text":
                self.assertEqual(decision.action, DuplexOutputAction.DIRECT_RESPONSE)
            else:
                self.assertIsNone(decision)

    def test_complete_rounds_and_tool_chain(self):
        messages = [{"role": "user", "content": "old", "video": object()},
                    {"role": "assistant", "content": "old answer"},
                    {"role": "user", "content": "current", "video": object()},
                    {"role": "assistant", "content": "call"},
                    {"role": "tool_response", "content": "result"},
                    {"role": "user", "content": "nudge", "aura_tool_nudge": True}]
        h = SimpleNamespace(messages=list(messages))
        trim_history(h, 1)
        self.assertEqual(h.messages, messages[2:])
        h.messages = list(messages)
        trim_history(h, 0, followup=True)
        self.assertEqual(h.messages, messages[2:])
        trim_history(h, 0)
        self.assertEqual(h.messages, [])
        h.messages = list(messages)
        trim_history(h, None)
        self.assertEqual(h.messages, messages)

    def test_listen_only_blocks_concurrent_release_during_playback(self):
        session = SimpleNamespace(config=SimpleNamespace(overlap_policy="listen_only"),
            capabilities=SimpleNamespace(supports_turn_commit_only=True, supports_concurrent_turn_requests=True))
        with patch.object(helpers, "response_in_progress", return_value=True):
            self.assertFalse(helpers.next_commit_allowed(session, None, concurrent_turn_requests_released=True))
            session.config.overlap_policy = "barge_in_on_speech"
            self.assertTrue(helpers.next_commit_allowed(session, None, concurrent_turn_requests_released=True))
        with patch.object(helpers, "response_in_progress", return_value=False):
            session.config.overlap_policy = "listen_only"
            self.assertTrue(helpers.next_commit_allowed(session, None, concurrent_turn_requests_released=True))


if __name__ == "__main__":
    unittest.main()
