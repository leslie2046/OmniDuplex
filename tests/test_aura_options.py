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

    def test_tts_session_update_preserves_tools_sampling_and_prior_request(self):
        plugin = AuraDuplexPlugin(Mock())
        config = DuplexSessionConfig(modalities=["audio","text"], temperature=0.3,
            extra_body={"tts_speaker":"Vivian","tts_language":"Chinese",
                        "tts_instruct":"calm","top_p":0.9,
                        "aura_max_tool_rounds":2,
                        "realtime_tools":[{"type":"function","name":"lookup",
                                            "parameters":{"type":"object"}}]})
        before = asyncio.run(plugin.prepare_runtime_config(config, model_config=None))
        import copy
        candidate = copy.deepcopy(config)
        candidate.apply_realtime_update({"extra_body":{"tts_speaker":"Ryan",
            "tts_language":"Auto","tts_instruct":""}}, session_id="s", audio_started=True)
        after = plugin.runtime_config_for_update(candidate, before)
        self.assertEqual(after["tts_speaker"], "Ryan")
        self.assertEqual(after["tts_language"], "Auto")
        self.assertEqual(after["tts_instruct"], "")
        self.assertEqual(before["tts_speaker"], "Vivian")
        self.assertEqual(before["tts_instruct"], "calm")
        for key in ("aura_tools","temperature","top_p","aura_max_tool_rounds"):
            self.assertEqual(after[key], before[key])
        for key,value in (("tts_speaker",""),("tts_language",42),("tts_instruct","x"*1001)):
            invalid = copy.deepcopy(candidate)
            invalid.extra_body[key] = value
            with self.assertRaises(DuplexRuntimeConfigError):
                plugin.runtime_config_for_update(invalid, before)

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

    def test_audio_only_wire_does_not_publish_assistant_text(self):
        from vllm_omni.engine.duplex.realtime_events import RealtimeProjectionState, project_internal_event
        for modes in (["audio"], ["audio", "text"]):
            state = RealtimeProjectionState(session_id="s")
            project_internal_event(state, {"type":"response.created","response_id":"r","modalities":modes})
            events = project_internal_event(state, {"type":"response.output_audio.delta","response_id":"r",
                                                    "text":"assistant reply"})
            wire = [e.to_realtime() for e in events]
            self.assertEqual("assistant reply" in str(wire), "text" in modes)
            done = project_internal_event(state, {"type":"response.done","response_id":"r",
                                                   "status":"completed"})
            self.assertEqual("assistant reply" in str([e.to_realtime() for e in done]), "text" in modes)

    def test_camera_optional_and_three_output_modalities(self):
        plugin = AuraDuplexPlugin(Mock())
        caps = plugin.capabilities(max_sessions=1)
        self.assertNotIn("video", caps.required_input_modalities)
        for audio, video in ((True, False), (False, True), (True, True)):
            self.assertIsNone(caps.validate_append_modalities(has_audio=audio, has_video=video))
        self.assertIsNotNone(caps.validate_append_modalities(has_audio=False, has_video=False))
        for modes in (["audio"], ["text"], ["audio", "text"]):
            self.assertEqual(caps.resolve_output_modalities(modes), modes)

    def test_pure_audio_turn_does_not_create_video(self):
        import base64
        import numpy as np
        from vllm_omni.engine.duplex.contracts import DuplexFence
        plugin = AuraDuplexPlugin(Mock())
        runtime = asyncio.run(plugin.prepare_runtime_config(
            DuplexSessionConfig(modalities=["audio"]), model_config=None))
        payload = {"audio":base64.b64encode(np.ones(1600,dtype="<f4").tobytes()).decode(),
                   "sample_rate_hz":16000,"format":"pcm_f32le"}
        plan = plugin.plan_append(request_id="voice", fence=DuplexFence("s",epoch=0,turn_id=1),
            session_config={"modalities":["audio"]}, runtime_config=runtime,
            seq=1, turn_seq=1, payload=payload, final=True, sampling_params=None)
        self.assertEqual(set(plan.prompt["multi_modal_data"]), {"audio"})
        self.assertNotIn("deferred_multi_modal_data", plan.prompt["additional_information"])
        self.assertEqual(plugin.data_plane._requests["voice"].modalities, ("audio",))
        self.assertTrue(plugin.prewarms_downstream_stages("voice"))

    def test_tool_round_limit_and_native_projection(self):
        from vllm_omni.engine.duplex.contracts import DuplexFence
        from vllm_omni.model_executor.models.aura_omni.duplex.data_plane import AuraDataPlaneContext
        plugin = AuraDuplexPlugin(Mock())
        tool = {"type":"function","name":"lookup","parameters":{"type":"object"}}
        config = DuplexSessionConfig(modalities=["text"],
            extra_body={"realtime_tools":[tool],"aura_max_tool_rounds":1})
        runtime = asyncio.run(plugin.prepare_runtime_config(config, model_config=None))
        self.assertEqual(runtime["aura_max_tool_rounds"], 1)
        runtime.update(aura_tool_batch=["call_1"],
                       aura_tool_pending=[{"call_id":"call_1","output":"ok"}])
        plan = plugin.plan_append(request_id="follow",fence=DuplexFence("s",epoch=0,turn_id=2),
            session_config={"modalities":["text"]},runtime_config=runtime,
            seq=1,turn_seq=1,payload={"type":"conversation"},final=True,sampling_params=None)
        self.assertNotIn("aura_tools",plan.prompt["additional_information"])
        self.assertFalse(plugin.data_plane._requests["follow"].allow_tool_calls)
        markup = "<|respond|><tool_call><function=lookup></function></tool_call>"
        for request_id, allow in (("allowed", True),("follow", False)):
            state = plugin.data_plane._requests.setdefault(request_id,_RequestState(audio_output=False))
            state.allow_tool_calls = allow
            out = SimpleNamespace(request_id=request_id,stage_id=plugin.stages.aura,
                finished=True, outputs=[SimpleNamespace(text=markup)])
            events = list(plugin.data_plane.project_output(out, context=AuraDataPlaneContext(modalities=("text",))))
            calls = [e for e in events if "aura_function_call" in e]
            self.assertEqual(len(calls), int(allow))
            if allow:
                self.assertEqual(plugin.parse_function_call(calls[0])["name"], "lookup")
                self.assertTrue(plugin.function_call_releases_turn(calls[0]))
            else:
                self.assertTrue(any(e.get("end_of_turn") for e in events))
        for bad in (0, 6, True, 1.5):
            with self.assertRaises(DuplexRuntimeConfigError):
                validated_options(DuplexSessionConfig(extra_body={"aura_max_tool_rounds":bad}))

    def test_stage_metrics_and_otel_retire_once(self):
        import time
        plugin = AuraDuplexPlugin(Mock())
        state = _RequestState(audio_output=False, modalities=("text",))
        plugin.data_plane._requests["timed"] = state
        now = time.perf_counter()
        req = SimpleNamespace(request_id="timed",stage_submit_perf={1:now-0.1},
                              streaming=SimpleNamespace(enabled=False))
        out = SimpleNamespace(request_id="timed",stage_id=1,finished=True,
                              outputs=[SimpleNamespace(text="answer",token_ids=[1,2])],
                              prompt_token_ids=[1,2,3])
        plugin.observe_stage_timing(1,out,req,Mock())
        events = list(plugin.data_plane.project_output(out))
        self.assertTrue(any(e.get("stage_metrics",{}).get("1",{}).get("omni_llm_input_tokens")==3 for e in events))
        self.assertNotIn("0",state.timing.stages)
        with patch("omniduplex_native.aura_timing.emit_request") as emit:
            plugin.data_plane.mark_terminal("timed")
            plugin.data_plane.mark_terminal("timed")
            emit.assert_called_once()
            self.assertEqual(emit.call_args.kwargs["pipeline"],"aura")
            self.assertEqual(emit.call_args.kwargs["modalities"],("text",))

    def test_typed_turn_selects_current_user_and_commits_only_after_submit(self):
        from vllm_omni.engine.duplex.contracts import DuplexFence
        from vllm_omni.model_executor.models.aura_omni.duplex.history import get_or_create_session_history, drop_session_history
        plugin = AuraDuplexPlugin(Mock())
        sid = "aura-text-test"
        history = get_or_create_session_history(sid)
        history.begin_user_turn("previous")
        history.commit_turn("previous answer")
        payload = {"type": "conversation", "_omniduplex_aura_typed": (12,)}
        session_config = {"conversation": [{"role":"user","content":"old item"},
            {"role":"assistant","content":"old answer"},
            {"role":"user","content":[{"type":"text","text":"new question"}]}],
            "conversation_item_ids": ("old","reply","new"),
            "conversation_user_source_ids": {"old":11,"new":12}, "modalities":["text"]}
        try:
            runtime = asyncio.run(plugin.prepare_runtime_config(
                DuplexSessionConfig(modalities=["text"], extra_body={"aura_history_turns":0}),
                model_config=None))
            self.assertEqual(plugin.input_stage_id(payload), plugin.stages.aura)
            self.assertEqual(plugin.input_stage_id({"type":"conversation"}), plugin.stages.asr)
            plan = plugin.plan_append(request_id="typed", fence=DuplexFence(sid,epoch=0,turn_id=1),
                session_config=session_config, runtime_config=runtime,
                seq=1, turn_seq=1, payload=payload, final=True, sampling_params=None)
            self.assertIn("new question", plan.prompt["prompt"])
            self.assertNotIn("old item", plan.prompt["prompt"])
            self.assertNotIn("previous answer", plan.prompt["prompt"])
            self.assertNotIn("multi_modal_data", plan.prompt)
            self.assertFalse(plugin.prewarms_downstream_stages("typed"))
            self.assertIsNone(history.pending_user)
            self.assertEqual(len(history.messages),2)
            plugin.commit_append_plan("typed")
            self.assertEqual(history.pending_user,"new question")
            self.assertEqual(history.messages,[])
            plugin.commit_model_context(session_id=sid,assistant_text="new answer")
            self.assertEqual(history.messages[0]["content"],"new question")
        finally:
            drop_session_history(sid)


if __name__ == "__main__":
    unittest.main()
