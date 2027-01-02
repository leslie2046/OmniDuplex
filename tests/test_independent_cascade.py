import asyncio
import base64
import json
import os
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
import yaml
from vllm_omni.config.omni_config import VllmOmniConfig
from vllm_omni.engine.duplex.session.model_channel import ModelChannel
from omniduplex_native.api_profile import REQUEST_KEY, prepare_profile
from omniduplex_native.bridge import asr2llm, judge_transcript
from omniduplex_native.text import clean_asr, render_prompt, speech_prefix
from omniduplex_native.pcm import CommitBuffer
from omniduplex_native.tool_parser import parser_name_for_config
from omniduplex_native.cascade import CascadeDuplexPlugin
from omniduplex_native.topology import build_pipeline


class IndependentCascadeTests(unittest.TestCase):
    def test_same_head_routes_local_and_api_tts(self):
        from omniduplex_native.api_tts_profile import STAGE_ID, SpeechUpdate, final_stage
        from omniduplex_native.api_tts_routes import TTS_INFO
        from vllm_omni.engine.duplex_orchestrator import DuplexOrchestrator
        from vllm_omni.engine.orchestrator import Orchestrator

        deploy = Path(__file__).resolve().parents[1] / "deploy/native/cascade_judge_9b.yaml"
        argv = ["serve", "--deploy-config", str(deploy), "--stage-id", "none"]
        with (patch.dict(os.environ, OMNI_TTS_API_ENABLED="1"),
              prepare_profile(yaml.safe_load(deploy.read_text()), argv)):
            pipeline = build_pipeline()
            resolved = VllmOmniConfig.from_pipeline_config(pipeline, deploy_config_path=argv[2])
            self.assertEqual(resolved.stage_by_id(3).model_stage, "qwen3_tts")
            self.assertEqual(resolved.stage_by_id(4).model_stage, "code2wav")
            self.assertEqual(resolved.stage_by_id(STAGE_ID).model_stage, "api_tts")
            route = {"route": "odt_" + "a" * 60, "connection_ref": "tts:example", "model_id": "voice-model"}
            local_final = final_stage({}, len(pipeline.stages))
            api_final = final_stage({TTS_INFO: route}, len(pipeline.stages))
            self.assertEqual((local_final, api_final), (4, STAGE_ID))
        plugin = CascadeDuplexPlugin(lambda *_: None)
        plugin.configure_pipeline(pipeline)
        plugin.data_plane.set_request("turn", ["text", "audio"], [])
        plugin.data_plane.requests["turn"].tts_configuration = {"route": route, "parameters": {}}
        plugin.data_plane.set_request("local", ["text", "audio"], [])
        self.assertFalse(plugin.prewarms_downstream_stages("turn"))
        self.assertTrue(plugin.prewarms_downstream_stages("local"))
        request = SimpleNamespace(request_id="turn", session_id="session", session_owned=True,
                                  final_stage_id=api_final, streaming=SimpleNamespace(bridge_states={}),
                                  skip_legacy_stage_forward=False)
        router = object.__new__(DuplexOrchestrator)
        router.plugin = plugin
        router.request_states = {"turn": request}
        router.stage_pools = {3: SimpleNamespace(append_text=AsyncMock()),
                              STAGE_ID: SimpleNamespace(append_text=AsyncMock())}
        router._submit_partial_stage_forward = AsyncMock()

        async def run():
            with patch.object(Orchestrator, "_route_output", new_callable=AsyncMock) as downstream:
                for text, finished in (("先", False), ("先说", False), ("", True)):
                    output = SimpleNamespace(text=text, finished=finished)
                    await router._route_output(2, 0, output, request, None)
                self.assertEqual(downstream.await_count, 3)
            router._submit_partial_stage_forward.assert_awaited_once()
            self.assertEqual(router._submit_partial_stage_forward.await_args.args[0].output.text, "先")
            self.assertEqual(router._submit_partial_stage_forward.await_args.args[0].target_stage_id, STAGE_ID)
            updates = [call.args[0] for call in router.stage_pools[STAGE_ID].append_text.await_args_list]
            self.assertEqual(updates, [SpeechUpdate("turn", "说"), SpeechUpdate("turn", "", True)])
            router.stage_pools[3].append_text.assert_not_awaited()
            self.assertFalse(request.skip_legacy_stage_forward)

        with patch.dict(os.environ, OMNIDUPLEX_INTERNAL_TTS_STAGE="1"):
            self.assertEqual(router._next_stage_id(2, request), STAGE_ID)
            self.assertEqual(router._next_stage_id(2, request, target_stage_id=3), 3)
            self.assertEqual(router._next_stage_id(2, SimpleNamespace(session_owned=True, final_stage_id=local_final)), 3)
            asyncio.run(run())

    def test_shared_bridge_routes_per_prompt(self):
        from omniduplex_native.api_routes import ROUTE_INFO
        info = {"instructions": "system", "cascade_prompt_budget": 1024}
        route = {"route": "managed", "model_id": "demo", "connection_ref": "model:one"}
        prompts = [{"additional_information": info},
                   {"additional_information": {**info, ROUTE_INFO: json.dumps(route)}}]
        with patch.dict(os.environ, {"OMNIDUPLEX_SHARED_LLM": "1"}, clear=True), \
                patch("omniduplex_native.bridge.cached_tokenizer_from_config"), \
                patch("omniduplex_native.bridge.output_text", side_effect=["本地问题", "远端问题"]), \
                patch("omniduplex_native.bridge.native_prompt", return_value="local") as render:
            local, api = asr2llm([None, None], prompts, target_model_config=None)
        render.assert_called_once()
        self.assertEqual(local["prompt"], "local")
        self.assertNotIn(REQUEST_KEY, local["additional_information"])
        payload = json.loads(api["additional_information"][REQUEST_KEY])
        self.assertEqual(payload["route"], route)
        self.assertEqual(payload["messages"][-1]["content"], "远端问题")

    def test_topology(self):
        pipeline = build_pipeline()
        roles = [s.model_stage for s in pipeline.stages]
        self.assertEqual(roles, ["asr", "response_judge", "llm", "qwen3_tts", "code2wav"])
        self.assertEqual(pipeline.stages[2].input_sources, (1,))
        self.assertFalse(pipeline.get_validation_errors())
        plugin = CascadeDuplexPlugin(lambda *_: None)
        plugin.configure_pipeline(pipeline)
        self.assertEqual(plugin.input_stage_id({"type": "conversation"}), roles.index("llm"))
        self.assertEqual(plugin.input_stage_id({"audio": "AAAAAA=="}), 0)

    def test_judge_profiles_resolve_with_structured_config(self):
        deploy_dir = Path(__file__).resolve().parents[1] / "deploy" / "native"
        pipeline = build_pipeline()
        for profile in ("cascade_judge_9b", "cascade_shared"):
            with self.subTest(profile=profile), ExitStack() as stack:
                path = deploy_dir / "cascade_judge_9b.yaml"
                argv = ["serve", "--deploy-config", str(path), "--stage-id", "none"]
                stack.enter_context(patch.dict(os.environ, {
                    "OMNIDUPLEX_SHARED_LLM": "1" if profile == "cascade_shared" else "0",
                    "OMNI_LLM_API_ROUTE_SECRET": "x"*64,
                }))
                prepared = prepare_profile(yaml.safe_load(path.read_text()), argv)
                if prepared is not None:
                    stack.enter_context(prepared)
                resolved = VllmOmniConfig.from_pipeline_config(pipeline, deploy_config_path=argv[2])
                stage = resolved.stage_by_id(1).model_config
                self.assertEqual(stage.model, "Qwen/Qwen3.5-4B")
                self.assertEqual(stage.model_arch, "Qwen3_5ForConditionalGeneration")
                self.assertEqual(stage.limit_mm_per_prompt, {"image": 0, "video": 0})
                llm = resolved.stage_by_id(2).model_config
                self.assertEqual(llm.model_arch, "Qwen3_5ForConditionalGeneration")
                self.assertEqual(llm.hf_overrides["omniduplex_tool_parser"], "qwen3_xml")
                self.assertEqual(parser_name_for_config(llm), "qwen3_xml")

    def test_api_asr_submission_uses_verified_route_and_rejects_late_result(self):
        from omniduplex_native.api_asr_routes import ASR_INFO
        from omniduplex_native.api_asr import ApiASRError
        route = json.dumps({"route": "oda_"+"a"*60, "connection_ref": "asr:pm_demo",
                            "model_id": "test-asr"})
        plugin = CascadeDuplexPlugin(lambda *_: None)
        plugin.api_asr = True
        plugin.streaming_asr = False
        plugin.configure_pipeline(build_pipeline())
        session = SimpleNamespace(epoch=1, runtime_config={ASR_INFO: route},
                                  capabilities=SimpleNamespace(supports_input_append=True))
        channel = SimpleNamespace(
            _ctx=SimpleNamespace(plugin=plugin, session=session,
                                 model_state=plugin.create_session_state(),
                                 run=SimpleNamespace(closing=False)),
            _append_via_data_plane=AsyncMock(return_value=None),
            _out=SimpleNamespace(emit=Mock()),
            send_runtime_error=Mock(),
        )
        audio = {"audio": "AAAAAA==", "format": "pcm_f32le", "sample_rate_hz": 16000,
                 "realtime_item_id": "item-1", "_streaming_asr_text": "forged"}
        async def run():
            with patch("omniduplex_native.api_asr_worker.committed_transcript",
                       new=AsyncMock(return_value="verified transcript")) as recognize:
                result = await ModelChannel.append_runtime_input(channel, audio, final=True, expected_epoch=1)
                self.assertEqual(result, (True, False))
                recognize.assert_awaited_once()
                self.assertEqual(recognize.call_args.args[0], route)
                submitted = channel._append_via_data_plane.call_args.args[0]
                self.assertEqual(submitted["_streaming_asr_text"], "verified transcript")
                self.assertEqual(plugin.input_stage_id(submitted), plugin.judge)
            channel._append_via_data_plane.reset_mock()

            async def late(*args):
                session.epoch = 2
                return "late"
            with patch("omniduplex_native.api_asr_worker.committed_transcript", new=late):
                result = await ModelChannel.append_runtime_input(channel, audio, final=True, expected_epoch=1)
                self.assertEqual(result, (True, False))
                channel._append_via_data_plane.assert_not_awaited()
            session.epoch = 1
            with patch("omniduplex_native.api_asr_worker.committed_transcript",
                       new=AsyncMock(side_effect=ApiASRError("ASR provider unavailable"))):
                result = await ModelChannel.append_runtime_input(channel, audio, final=True, expected_epoch=1)
                self.assertEqual(result, (False, False))
                channel._append_via_data_plane.assert_not_awaited()
                channel.send_runtime_error.assert_called_once()
        asyncio.run(run())

    def test_pcm_rollback(self):
        buf = CommitBuffer()
        buf.prepare_append({"audio": "AAAAAA==", "sample_rate_hz": 16000, "format": "pcm_f32le"},
                           operation_id="a", chunk_period_ms=1000, allow_emit=False)
        reservation = buf.prepare_commit(operation_id="b", chunk_period_ms=1000)
        self.assertEqual(reservation.byte_count, 4)
        reservation.rollback()
        self.assertEqual(buf.pending_byte_count, 4)
        self.assertTrue(buf.had_speech)

    def test_text_and_tool_boundaries(self):
        self.assertEqual(clean_asr("language Chinese<asr_text>你好"), "你好")
        self.assertEqual(speech_prefix("你好<tool_ca"), "你好")
        self.assertEqual(speech_prefix("<think>hidden</think>你好"), "你好")
        self.assertEqual(parser_name_for_config(SimpleNamespace(hf_overrides={"omniduplex_tool_parser":"qwen3_json"})), "qwen3_json")
        self.assertEqual(parser_name_for_config(SimpleNamespace(hf_overrides={"omniduplex_tool_parser":"qwen3_xml"})), "qwen3_xml")
        self.assertIn("你好", render_prompt("system", [{"role": "user", "content": "你好"}], []))

    def test_tool_batches_keep_explicit_input_and_retire_on_new_turn(self):
        plugin = CascadeDuplexPlugin(lambda *_: None)
        plugin.configure_pipeline(build_pipeline())
        plugin.llm_context_limit = 8192
        runtime = {"instructions": "test", "tts_speaker": "Vivian", "tts_language": "Chinese", "tts_instruct": ""}
        config = {"conversation": [{"role": "user", "content": "test"}],
                  "conversation_user_source_ids": {"ignored": 2, "typed": 5, "other": 11},
                  "stage_sampling_params": [None, None, SimpleNamespace(max_tokens=512)]}

        def submit(rid, payload, expected):
            with patch("omniduplex_native.cascade.native_prompt", return_value="prompt"):
                prompt = plugin.plan_append(request_id=rid, fence=None, session_config=config,
                    runtime_config=runtime, seq=0, turn_seq=0, payload=payload, final=True, sampling_params=None).prompt
            self.assertEqual(plugin.data_plane.requests[rid].input_item_id, expected)
            runtime.update(plugin.runtime_patch_for_submitted_prompt(prompt))
            self.assertNotIn("_cascade_input_item_id", prompt)

        def batch(*calls):
            for cid in calls:
                runtime.update(plugin.note_published_function_call(runtime, call_id=cid, history_len=1))
            for cid in reversed(calls):
                runtime.update(plugin.runtime_config_for_function_output(None, runtime, {
                    "call_id":cid, "name":"lookup", "arguments":"{}", "output":"ok"}))
            self.assertTrue(plugin.has_pending_tool_followup(runtime))

        bare = {"type": "conversation"}
        submit("voice", {"realtime_item_id":"voice-id", "audio":base64.b64encode(bytes(4)).decode(),
                         "format":"pcm_f32le", "sample_rate_hz":16000}, "voice-id")
        batch("weather","air")
        submit("follow-1", bare, "voice-id")
        batch("route")
        submit("follow-2", bare, "voice-id")
        self.assertEqual(len(runtime["cascade_exchanges"]), 2)
        batch("stale")
        submit("new-text", {**bare, "_cascade_typed_sources": (5,)}, "typed")
        self.assertFalse(runtime["cascade_exchanges"])
        batch("lookup")
        submit("text-follow", bare, "typed")
        batch("cancelled")
        runtime.update(plugin.retire_pending_function_output(None, runtime))
        self.assertIsNone(runtime["cascade_input_item_id"])
        submit("ambiguous", {**bare, "_cascade_typed_sources": (5,11)}, None)

    def test_judge_rejection_removes_only_that_input_from_future_prompts(self):
        plugin = CascadeDuplexPlugin(lambda *_: None)
        plugin.configure_pipeline(build_pipeline())
        plugin.llm_context_limit = 8192
        state = plugin.create_session_state()
        config = {
            "conversation": [
                {"role": "user", "content": "你是谁？"},
                {"role": "assistant", "content": "我是语音助手。"},
                {"role": "user", "content": [{"type": "audio_url", "transcript": "现在几点啦？"}]},
                {"role": "user", "content": [{"type": "audio_url"}]},
            ],
            "conversation_item_ids": ("accepted", "answered", "rejected", "next"),
            "conversation_user_source_ids": {"accepted": 1, "rejected": 2, "next": 3},
            "stage_sampling_params": [None, None, SimpleNamespace(max_tokens=512)],
        }
        runtime = {"instructions": "system", "tts_speaker": "Vivian", "tts_language": "Chinese", "tts_instruct": ""}

        def audio_prompt(request_id, item_id):
            payload = {"audio": base64.b64encode(b"\0" * 4).decode(), "format": "pcm_f32le",
                       "sample_rate_hz": 16000, "is_speech": True, "realtime_item_id": item_id}
            prompt_config = plugin.prepare_prompt_config(config, state=state, payload=payload)
            return plugin.plan_append(request_id=request_id, fence=None, session_config=prompt_config,
                                      runtime_config=runtime, seq=0, turn_seq=0, payload=payload,
                                      final=True, sampling_params=None).prompt

        audio_prompt("listen-only", "rejected")
        session = SimpleNamespace(session_id="session", epoch=1, active_request_id="listen-only",
                                  active_response_id=None, capabilities=SimpleNamespace(emits_audio=True),
                                  clear_request=Mock())
        channel = SimpleNamespace(
            _ctx=SimpleNamespace(plugin=plugin, model_state=state, session=session,
                                 run=SimpleNamespace(fast_path_active=False, closing=False)),
            _out=SimpleNamespace(auto_responds=lambda: False, emit=Mock()),
            _end_active_response_before_future_model_turn=Mock(),
            _terminal_listen_turn_id=Mock(return_value=None), _attach_runtime_metadata=Mock(),
            _abort_request=AsyncMock(), _release_ephemeral_request=AsyncMock(),
        )
        asyncio.run(ModelChannel._on_model_listen(
            channel, {"model_listen": True, "end_of_turn": True, "listen_source": "response_judge",
                      "abort_data_plane_request": True},
            model_turn_id=None, data_plane_request_id="listen-only", expected_epoch=1,
        ))
        self.assertEqual(channel._out.emit.call_args.args[0]["type"], "response.listen")
        self.assertTrue(plugin.data_plane.is_terminal("listen-only"))
        source = audio_prompt("accepted-next", "next")
        self.assertEqual(plugin.data_plane.requests["accepted-next"].input_item_id, "next")
        with patch("omniduplex_native.bridge.output_text", return_value="讲个故事。"):
            judge_input = json.loads(judge_transcript(None, source))
            self.assertEqual(judge_input["current_utterance"], "讲个故事。")
            self.assertEqual(judge_input["previous_turn"]["user"], "你是谁？")
            with patch("omniduplex_native.bridge.api_stage_enabled", return_value=True):
                api = asr2llm([None], source, target_model_config=None)[0]
                messages = json.loads(api["additional_information"][REQUEST_KEY])["messages"]
                self.assertEqual([msg["content"] for msg in messages],
                                 ["system", "你是谁？", "我是语音助手。", "讲个故事。"])
            with patch("omniduplex_native.bridge.api_stage_enabled", return_value=False), patch(
                "omniduplex_native.bridge.cached_tokenizer_from_config"
            ), patch("omniduplex_native.bridge.native_prompt", return_value="rendered") as render:
                asr2llm([None], source, target_model_config=None)
                self.assertEqual(render.call_args.args[2], messages[1:])
        self.assertEqual(config["conversation"][2]["content"][0]["transcript"], "现在几点啦？")
        self.assertIs(plugin.prepare_prompt_config(config, state=plugin.create_session_state(), payload={}), config)

        runtime = plugin.runtime_config_for_update(
            SimpleNamespace(extra_body={"cascade_history_turns": 0}, instructions="system", voice=None),
            runtime,
        )
        limited_source = audio_prompt("limited-next", "next")
        with patch("omniduplex_native.bridge.output_text", return_value="讲个故事。"), patch(
            "omniduplex_native.bridge.api_stage_enabled", return_value=True
        ):
            self.assertEqual(json.loads(judge_transcript(None, limited_source))["previous_turn"]["user"], "你是谁？")
            api = asr2llm([None], limited_source, target_model_config=None)[0]
            messages = json.loads(api["additional_information"][REQUEST_KEY])["messages"]
            self.assertEqual([msg["content"] for msg in messages], ["system", "讲个故事。"])

        # Reusing the public item ID for a new source must not hide its input.
        config["conversation_user_source_ids"]["rejected"] = 4
        retained = plugin.prepare_prompt_config(config, state=state, payload={})
        self.assertIn("rejected", retained["conversation_item_ids"])
        self.assertFalse(state.rejected_user_sources)


if __name__ == "__main__":
    unittest.main()
