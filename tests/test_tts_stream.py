import asyncio
import json
import os
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import numpy as np

from omniduplex_native.tts_text import SpeechText, spoken_text
from omniduplex_native.api_tts_profile import REQUEST_KEY, SpeechUpdate
from omniduplex_native.tts_stream import Append, TextStream, api_prompt, aura_plan, condition, plan, plan_api, route_native_append, submit_append


class OmniClientError(ValueError):
    pass


class StreamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.pool = NS(stage_vllm_config=NS(model_config=object()), append_text=AsyncMock())
        self.router = NS(stage_pools={3: self.pool}, _stage_receives_async_chunks=lambda _: False)
        self.req = NS(request_id="turn", session_id="session", session_owned=True, final_stage_id=4,
                      streaming=NS(bridge_states={}), prompt={})
        self.plugin = NS(stages=NS(aura=2), data_plane=NS(_requests={"turn": NS(audio_output=True)}))
        self.modules = patch.dict(sys.modules, {
            "vllm.tokenizers": NS(cached_tokenizer_from_config=lambda _: NS(
                encode=lambda s, add_special_tokens: list(s.encode()))),
            "vllm_omni.engine.messages": NS(TextInputUpdate=NS),
            "vllm_omni.errors": NS(OmniClientError=OmniClientError),
            "vllm_omni.engine.duplex.plugin": NS(PartialStageForward=NS),
            "vllm_omni.engine.duplex.sentence_tts": NS(
                SentenceTtsOutput=lambda rid, text: NS(request_id=rid, text=text)),
            "vllm_omni.model_executor.models.aura_omni.duplex.sentence_tts": NS(
                stage1_tts_text=lambda _, out, **kw: out.text, _note_talker_handoff=lambda *_: None),
            "vllm_omni.model_executor.stage_input_processors.aura_omni": NS(
                _speech_text=lambda s, *, incremental: s.removeprefix("<|respond|>"),
                is_control_text_prefix=lambda s: "<|respond|>".startswith(s),
                is_effectively_silent=lambda s: s == "<|silent|>"),
        })
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def feed(self, text, final=False, aura=False):
        out = NS(text=text, finished=final)
        if aura:
            return aura_plan(self.plugin, self.router, 2, out, self.req)
        return plan(self.router, 2, out, self.req, llm=2)

    async def test_single_prompt_across_punctuation(self):
        first = self.feed("你")
        self.assertTrue(first.is_final_update)
        info = {}
        condition(info, first.output)
        self.assertEqual(info["non_streaming_mode"], [False])
        self.assertFalse(info["input_stream"]["final"])
        self.assertIsNone(self.feed("你"))
        for text, final in [("你好。", False), ("你好。 第二", False), ("你好。 第二句", True),
                            ("你好。 第二句", True)]:
            await submit_append(self.pool, "turn", self.feed(text, final))
        updates = [call.args[0] for call in self.pool.append_text.await_args_list]
        self.assertEqual([u.final for u in updates], [False, False, True])
        self.assertTrue(all(u.request_id == "turn" for u in updates))
        ids = info["input_stream"]["token_ids"] + sum([u.token_ids for u in updates], [])
        self.assertEqual(bytes(ids).decode(), "你好。 第二句")

    def test_native_markup_and_emoji_do_not_start_or_revise_talker(self):
        for aura in (False, True):
            self.req.streaming.bridge_states.clear()
            self.assertIsNone(self.feed("🌳**", aura=aura))
            first = self.feed("🌳**你", aura=aura)
            self.assertEqual(first.output.text, "你")
            self.assertEqual(bytes(first.output.omniduplex_input_ids).decode(), "你")
            second = self.feed("🌳**你好**。", aura=aura)
            self.assertEqual(bytes(second.token_ids).decode(), "好。")
            self.assertIsNone(self.feed("🌳**你好**。👩", aura=aura))
            self.assertEqual(self.feed("🌳**你好**。👩‍💻", True, aura=aura), Append([], True))

    def test_initial_indented_code_is_not_spoken(self):
        self.assertIsNone(self.feed("    print(1)"))
        self.assertEqual(self.feed("    print(1)\n\n正文").output.text, "正文")

    def test_table_and_fenced_code_never_reach_native_tokens(self):
        for aura in (False, True):
            self.req.streaming.bridge_states.clear()
            source = "## 提醒\n|名称|价格|\n|---|---|\n|水|3|\n```py\nprint(1)\n```\n记得带伞。"
            tokens = []
            for n in range(1, len(source) + 1):
                plan = self.feed(source[:n], final=n == len(source), aura=aura)
                if plan is not None:
                    tokens.extend(plan.token_ids if isinstance(plan, Append) else plan.output.omniduplex_input_ids)
            self.assertEqual(bytes(tokens).decode(), "提醒\n记得带伞。")

    def test_no_speech_and_emoji_only_final(self):
        def api(text, final):
            return plan_api(2, NS(text=text, finished=final), self.req, llm=2)
        self.assertIsNone(api("🍀", False))
        self.assertIsNone(api("🍀🇨🇳", True))
        self.req.streaming.bridge_states.clear()
        self.assertEqual(api("🌳早", False).output.text, "早")
        self.assertEqual(api("🌳早☕", True), SpeechUpdate("turn", "", True))

    def test_markdown_across_arbitrary_boundaries(self):
        for text, expected in [
            ("## **标题** 🥳\n> - 试试 ~~热茶~~ 和 `代码`。", "标题\n试试 热茶 和 代码。"),
            ("看[官网](https://example.org/a(b))和![示意图](a.png)。", "看官网和示意图。"),
            ("- **价格** -3.5，C#、foo_bar、100%。", "价格 -3.5，C#、foo_bar、100%。"),
            ("```python\nprint(123)\n```", ""),
            ("👩🏽‍💻今天🇨🇳喝☕️茶❤️", "今天喝茶"),
        ]:
            self.assertEqual(spoken_text(text), expected)
            for split in range(len(text)+1):
                stream = SpeechText(markdown=True)
                result = stream.feed(text[:split]) + stream.feed(text[split:], final=True)
                self.assertEqual(result.strip(), expected, (text, split))
        self.assertEqual(spoken_text("1️⃣#️⃣*️⃣"), "")
        self.assertEqual(spoken_text("版本 123 #1", markdown=False), "版本 123 #1")

    def projection(self, encode_audio=None):
        with patch.dict(sys.modules, {
            "vllm_omni.engine.duplex.contracts": NS(duplex_resource_request_belongs_to_session=None,
                                                   duplex_turn_id_from_request_id=lambda _: 1),
            "vllm_omni.engine.duplex.plugin": NS(DuplexDataPlane=object),
            "vllm_omni.outputs.duplex": NS(get_duplex_output_decision=lambda _: None),
            "omniduplex_native.tool_parser": NS(extract_native_calls=lambda *_: []),
        }):
            from omniduplex_native.projection import CascadeDataPlane
            return CascadeDataPlane(encode_audio)

    def test_speech_plan_bypasses_chat_history_tools_and_route_overrides(self):
        import ast
        from pathlib import Path
        from collections.abc import Mapping
        from unittest.mock import Mock
        from omniduplex_native.api_tts_routes import TTS_INFO, TTS_PARAMETERS

        # Run the plugin's real planning methods without importing GPU modules.
        from omniduplex_native import tts_stream
        path = Path(tts_stream.__file__).with_name("cascade.py")
        methods = [node for node in ast.walk(ast.parse(path.read_text()))
                   if isinstance(node, ast.FunctionDef) and node.name in
                   ("input_stage_id", "plan_append", "speech_plan")]
        ns = dict(Mapping=Mapping, DuplexAppendPlan=NS, API_SPEECH_KEY=REQUEST_KEY,
                  TTS_INFO=TTS_INFO, TTS_PARAMETERS=TTS_PARAMETERS, json=json,
                  IO_ENABLED="capture", spoken_text=spoken_text)
        exec(compile(ast.Module(methods, []), str(path), "exec"), ns)
        # Execute the real bridge function as well as the speech planner.
        # The runtime object follows the actual StagePool model config;
        # the CPU fixture needs neither model downloads nor GPU weights.
        config = NS(skip_tokenizer_init=False, tokenizer="speech-tokenizer",
                    tokenizer_revision="r", tokenizer_mode="auto",
                    hf_config=NS(talker_config=NS(spk_id={"local":0},codec_language_id={},
                                                  spk_is_dialect={})))
        plugin = NS(data_plane=self.projection(), talker_runtime_config=config)
        plugin.speech_plan = ns["speech_plan"].__get__(plugin)
        voice = {"voice":"configured"}
        route = {"route":"verified"}
        bridge = path.with_name("bridge.py")
        method = next(n for n in ast.parse(bridge.read_text()).body
                      if isinstance(n, ast.FunctionDef) and n.name == "talker_prompt")
        def tokenizer_from_config(value):
            # Same mandatory attribute access that caused the user's error.
            self.assertFalse(value.skip_tokenizer_init)
            self.assertIs(value, config)
            self.assertEqual(value.tokenizer, "speech-tokenizer")
            return NS(encode=lambda text, **kw: [1,2])
        def estimate(**kw):
            self.assertEqual(kw["tokenize_prompt"]("test"),[1,2])
            return 3
        bridge_ns=dict(cached_tokenizer_from_config=tokenizer_from_config,
                       Qwen3TTSPromptEmbedsBuilder=NS(estimate_prompt_len_from_additional_information=estimate),
                       OmniTokensPrompt=lambda **kw:kw, condition=condition)
        exec(compile(ast.Module([method],[]),str(bridge),"exec"),bridge_ns)
        talker = Mock(wraps=bridge_ns["talker_prompt"])
        with patch.dict(sys.modules, {"omniduplex_native.bridge":NS(talker_prompt=talker)}):
            for stage in (3,5):
                key = str(stage)
                payload = {"type":"omniduplex.speech", "speech_stage":stage,"text":"通知",
                           "final":stage==3, "route":"foreign", "parameters":{"voice":"foreign"}}
                self.assertEqual(ns["input_stage_id"](plugin,payload),stage)
                runtime = {TTS_INFO:route,TTS_PARAMETERS:voice} if stage==5 else {"tts_speaker":"local"}
                plan = ns["plan_append"](plugin,request_id=key,fence=NS(session_id="owner"),
                    runtime_config=runtime,session_config={},seq=0,turn_seq=0,payload=payload,
                    final=True,sampling_params=None)
                if stage==5:
                    data = json.loads(plan.prompt["additional_information"][REQUEST_KEY])
                    self.assertEqual(data,dict(route=route,parameters=voice,session="owner",text="通知",final=False))
                else:
                    talker.assert_called_once_with("通知",runtime,plugin.talker_runtime_config)
                    self.assertEqual(plan.prompt["prompt_token_ids"],[0,0,0])
                    self.assertEqual(plan.prompt["additional_information"]["text"],["通知"])
                    self.assertEqual(plan.prompt["additional_information"]["speaker"],["local"])
                state = plugin.data_plane.requests[key]
                self.assertEqual(state.tools,[])
                self.assertIsNone(state.input_item_id)
                self.assertEqual(state.speech,"通知")

    async def test_direct_response_owns_updates_and_projects_only_tts(self):
        from omniduplex_native.direct_speech import handle, TTS_INFO
        from unittest.mock import Mock
        plane = self.projection(lambda *_: "encoded")
        plane.configure(2, 4, api_tts_stage=5)
        session = NS(config=NS(resolved_modalities=["audio"], playback_commit_policy="ack_only"),
                     runtime_config={"_speech_enabled":True}, active_response_id=None,
                     active_request_id="native", unanswered_user_items=lambda:0)
        plugin = NS(plugin_id="omniduplex_cascade", llm=2, api_tts_stage=5, data_plane=plane,
                    has_pending_tool_followup=lambda _:False, observe_stage_append=Mock(), talker_runtime_config=None)
        sends = []

        async def start(payload, **options):
            self.assertEqual(options, dict(final=True, precreate_response=True))
            sends.append(payload)
            session.active_response_id = "response"
            plane.set_request("native", ["text","audio"], [])
            state = plane.requests["native"]
            state.speech = payload["text"]
            if TTS_INFO in session.runtime_config:
                state.tts_configuration = {"route":"verified"}
            return asyncio.create_task(asyncio.sleep(0, result=True))

        deployment = NS(model="Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice", revision="rev")
        model = NS(model=deployment.model, skip_tokenizer_init=False,
                   hf_config=NS(talker_config=NS(spk_id={"vivian":0})),
                   tokenizer="tokenizer",tokenizer_revision="rev",tokenizer_mode="auto")
        local_pool = NS(stage_vllm_config=NS(model_config=deployment))
        runner = NS(session=session,plugin=plugin,run=NS(closing=False),tasks=NS(),_background_tasks=set(),
                    stage_port=NS(stage_pools={3:local_pool,5:self.pool}),_start_append=start,
                    model_state=NS(speech_since_commit=True, committed_audio_payload=None),
                    _emit_error=Mock(),_apply_response_create_options=Mock(return_value=None))
        async def send(text, first, final):
            cmd = NS(event_id="signal", signal_payload=dict(request_id="notice",text=text,start=first,final=final))
            with patch.dict(sys.modules, {"vllm_omni.engine.duplex.session.helpers":
                                          NS(response_in_progress=lambda s,t:bool(s.active_response_id))}):
                await handle(runner,cmd)

        await send("busy",True,True)
        self.assertEqual(runner._emit_error.call_args.args[0],"speech_busy")
        runner.model_state.speech_since_commit=False
        await send("requires commit",True,False)
        self.assertFalse(sends)
        # Regression: deployment config has no skip_tokenizer_init or
        # hf_config and cannot ever be used as runtime prompt config.
        await send("本地",True,True)
        self.assertFalse(sends)
        self.assertEqual(runner._emit_error.call_args.args[0],"speech_unavailable")
        self.assertIsNone(plugin.talker_runtime_config)
        local_pool.stage_vllm_config.model_config=model
        await send("本地",True,True)
        self.assertEqual(sends[-1]["speech_stage"],3)
        self.assertIs(plugin.talker_runtime_config,model)
        self.assertNotIn("model_config",sends[-1])
        self.assertNotIn("talker_runtime_config",sends[-1])
        runner._apply_response_create_options.assert_called_once_with(
            {"conversation":"none","metadata":{"source":"speech","request_id":"notice"}})
        session.active_response_id=None
        local_pool.stage_vllm_config.model_config=NS(**vars(model))
        await send("本地",True,True)
        self.assertEqual(len(sends),1)
        self.assertEqual(runner._emit_error.call_args.args[0],"speech_unavailable")
        self.assertIs(plugin.talker_runtime_config,model)
        # API route remains independent, including when local runtime isn't valid.
        local_pool.stage_vllm_config.model_config=deployment
        session.runtime_config[TTS_INFO] = {"route":"verified"}
        await send("第一段",True,False)
        self.assertEqual(sends[-1]["speech_stage"],5)
        await send("第二段",False,False)
        await send("",False,True)
        self.assertTrue(await runner._direct_speech[2])
        self.assertEqual([c.args[0] for c in self.pool.append_text.await_args_list],
                         [SpeechUpdate("native","第二段",False),SpeechUpdate("native","",True)])
        output = NS(request_id="native",stage_id=5,finished=True,
                    multimodal_output={"audio":np.zeros(2400),"sr":24000})
        subtitle, audio = plane.project_output(output,None)
        self.assertTrue(subtitle["direct_speech"])
        self.assertEqual(subtitle["text"],"第一段第二段")
        self.assertNotIn("omniduplex_input_item_id",subtitle)
        self.assertEqual(audio["audio_duration_ms"],100)
        self.assertTrue(audio["end_of_turn"])
        await send("late",False,True)
        self.assertEqual(runner._emit_error.call_args.args[0],"speech_conflict")
        self.assertEqual(self.pool.append_text.await_count,2)

    def test_audio_cursor_matches_whole_pcm_milliseconds_on_every_delta(self):
        plane = self.projection(lambda *_: "encoded")
        plane.configure(2, 4, api_tts_stage=5)
        # The last two fractional chunks used to push the sum of rounded
        # deltas to 1801 ms, beyond the browser's final 1800 ms ACK.
        cases = {
            "api": (5, 24000, [9000, 9600, 9594, 9600, 5412]),
            "local": (4, 24000, [9609] * 100),
            "other": (5, 22050, [1024] * 80),
        }
        for rid, (stage, _, _) in cases.items():
            plane.set_request(rid, ("text", "audio"), [])
            if stage == 5:
                plane.requests[rid].tts_configuration = {"route": "api"}
        totals = dict.fromkeys(cases, 0)
        for i in range(max(len(chunks) for _, _, chunks in cases.values())):
            for rid, (stage, rate, chunks) in cases.items():
                if i >= len(chunks):
                    continue
                final = i == len(chunks) - 1
                output = NS(request_id=rid, stage_id=stage, finished=final,
                            multimodal_output={"audio": np.zeros(chunks[i]), "sr": rate})
                event, = plane.project_output(output, None)
                self.assertEqual(event["end_of_turn"], final)
                self.assertEqual(event["audio_data"], "encoded")
                totals[rid] += event["audio_duration_ms"]
                self.assertEqual(totals[rid], sum(chunks[:i + 1]) * 1000 // rate, (rid, i))
        self.assertEqual(totals["api"], 1800)

    def test_actual_api_tts_diagnostics_are_request_local_at_terminal(self):
        from omniduplex_native.tts_performance import CACHE_HIT, WS_REUSED, TEXT, AUDIO, DELAY
        from omniduplex_native.request_trace import request_trace_snapshot
        plane = self.projection(lambda *_: "encoded")
        plane.configure(2,4,api_tts_stage=5)
        metrics = {CACHE_HIT:True,WS_REUSED:False,TEXT:10,AUDIO:150,DELAY:140}
        for rid in ("a","b"):
            plane.set_request(rid, ("audio",), [])
            plane.requests[rid].tts_configuration = {"route":"api"}
        def project(rid, mm):
            event, = plane.project_output(NS(request_id=rid,stage_id=5,finished=True,multimodal_output=mm),None)
            return request_trace_snapshot(event)
        actual = project("a", {"_omni_api_tts_performance":metrics})
        assert actual["stages"]["5"] == metrics
        assert project("b", {}) is None

    def test_only_emitted_samples_count_and_remainder_stays_with_request(self):
        encoded = iter(["", "first", "last", "fresh"])
        plane = self.projection(lambda *_: next(encoded))

        def project(n, final=False):
            output = NS(request_id="r", stage_id=4, finished=final,
                        multimodal_output={"audio": np.zeros(n), "sr": 24000})
            return list(plane.project_output(output, None))

        plane.set_request("r", ("audio",), [])
        self.assertEqual(project(48), [])
        self.assertEqual(project(23)[0]["audio_duration_ms"], 0)
        self.assertEqual(project(24)[0]["audio_duration_ms"], 1)
        eof, = project(0, final=True)
        self.assertTrue(eof["audio_complete"])
        self.assertNotIn("audio_duration_ms", eof)
        plane.mark_terminal("r")
        plane.set_request("r", ("audio",), [])
        self.assertEqual(project(2, final=True)[0]["audio_duration_ms"], 0)

    def test_display_stream_keeps_markup_emoji_and_html(self):
        plane = self.projection()
        for rid, source in (("rich", "**喝茶**<br>☕"), ("silent", "🌳☕"),
                            ("tables", "|表头|\n|---|\n|值|\n```py\n代码\n```")):
            plane.set_request(rid, ("text", "audio"), [])
            events = []
            for n in range(1, len(source)+1):
                output = NS(request_id=rid, stage_id=2, finished=n == len(source), text=source[:n])
                events.extend(plane.project_output(output, None))
            self.assertEqual("".join(e.get("text", "") for e in events), source)
            self.assertEqual(plane.requests[rid].text, source)
            self.assertEqual(sum(bool(e.get("end_of_turn")) for e in events), int(rid != "rich"))

    def test_tools_and_empty_eof(self):
        self.assertIsNone(self.feed("<think>hidden"))
        self.assertIsNone(self.feed("<tool_call>{}</tool_call>", True))
        self.feed("查询")
        for tail in ["<to", "<tool_call>", "<tool_call>{}"]:
            self.assertIsNone(self.feed("查询" + tail))
        self.assertEqual(self.feed("查询<tool_call>{}</tool_call>", True), Append([], True))

    def test_aura(self):
        with patch.dict(os.environ, OMNI_INCREMENTAL_TTS="0"):
            self.assertIsNone(self.feed("你好", aura=True))
        with patch.dict(os.environ, OMNI_INCREMENTAL_TTS="1"):
            self.assertIsNone(self.feed("<|sil", aura=True))
            self.assertIsNone(self.feed("<|silent|>", True, True))
            self.assertEqual(self.feed("<|respond|>早", aura=True).output.text, "早")
            self.assertEqual(self.feed("<|respond|>早。好", True, True), Append(list("。好".encode()), True))

    async def test_cancel_propagates(self):
        self.pool.append_text.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await submit_append(self.pool, "turn", Append([7], False))

    def test_complete_or_text_only(self):
        self.assertIsNone(self.feed("全部", True))
        self.req.final_stage_id = 2
        self.assertIsNone(self.feed("仅文本"))
        info = {}
        condition(info, NS())
        self.assertEqual(info, {})

    def test_revision_and_utf8_tail(self):
        stream = TextStream()
        self.assertEqual(stream.advance("你�", False), "你")
        self.assertEqual(stream.advance("你好", False), "好")
        with self.assertRaises(ValueError):
            stream.advance("再见", True)

    def test_api_cumulative_text_and_blank_terminal(self):
        def api(text, final=False):
            out = NS(outputs=[NS(cumulative_text=text, text="")], finished=final)
            return plan(self.router, 2, out, self.req, llm=2)
        self.assertEqual(api("第一").output.text, "第一")
        self.assertEqual(api("第一句。第二"), Append(list("句。第二".encode()), False))
        self.assertEqual(api("", True), Append([], True))

    def test_api_tts_cumulative_text_tool_filter_and_terminal(self):
        self.req.final_stage_id = 3

        def feed(text, final=False):
            return plan_api(2, NS(text=text, finished=final), self.req, llm=2)

        self.assertIsNone(feed("<think>private plan"))
        first = feed("<think>private plan</think>第")
        prompt = api_prompt([first.output])[0]
        self.assertEqual(json.loads(prompt["additional_information"][REQUEST_KEY]),
                         {"text": "第", "session": "session", "final": False})
        self.assertEqual(feed("第一段<tool_call>{}"), SpeechUpdate("turn", "一段"))
        self.assertEqual(feed("", True), SpeechUpdate("turn", "", True))
        self.assertEqual(feed("第一段", True), SpeechUpdate("turn", ""))

    def test_api_tts_terminal_only_or_no_audio(self):
        def feed(text, final=False):
            return plan_api(2, NS(text=text, finished=final), self.req, llm=2, terminal_only=True)

        self.assertIsNone(feed("你好"))
        first = feed("你好", True)
        self.assertTrue(first.output.tts_final)
        self.req.final_stage_id = 2
        self.assertIsNone(feed("只输出文字", True))

    def router_for_append(self):
        self.router.request_states = {"turn": self.req}
        self.router.duplex_session_config = NS(max_sessions=4)
        self.router.plugin = NS(capabilities=lambda **kw: NS(supports_core_resumable_request=False))
        self.router._handle_forward_failure = AsyncMock(return_value=True)
        return self.router

    async def test_native_append_rejection_is_scoped_to_exact_turn_and_next_is_usable(self):
        router = self.router_for_append()
        other = NS(request_id="parallel", session_owned=True)
        router.request_states["parallel"] = other
        async def reject_or_work(update):
            if update.request_id == "turn":
                raise OmniClientError("No active input stream for request turn")
        self.pool.append_text.side_effect = reject_or_work
        async def fail(request_id, stage, req, exc):
            self.assertEqual(request_id, "turn")
            self.assertEqual(stage, 3)
            self.assertIs(req, self.req)
            self.assertEqual(exc.code, "native_tts_input_stream_closed")
            self.assertNotIn("request " + request_id, str(exc))
            router.request_states.pop(request_id)
            return True
        router._handle_forward_failure.side_effect = fail
        failed, succeeded = await asyncio.gather(
            route_native_append(router, 3, self.req, Append([1], False)),
            route_native_append(router, 3, other, Append([2], False)))
        self.assertFalse(failed)
        self.assertTrue(succeeded)
        self.assertEqual(router._handle_forward_failure.await_count, 1)
        next_request = NS(request_id="next", session_owned=True)
        router.request_states["next"] = next_request
        self.assertTrue(await route_native_append(router, 3, next_request, Append([], True)))
        self.assertEqual([x.args[0].request_id for x in self.pool.append_text.await_args_list],
                         ["turn","parallel","next"])

    async def test_retired_request_is_not_forwarded_or_reported_as_new_turn(self):
        router = self.router_for_append()
        # A new owner has the same key but a different state, so even the
        # original request ID is insufficient to justify a stale append.
        router.request_states["turn"] = NS(request_id="turn")
        self.assertFalse(await route_native_append(router, 3, self.req, Append([1], False)))
        self.pool.append_text.assert_not_awaited()
        router.request_states["turn"] = self.req
        async def cancel_while_appending(update):
            router.request_states.pop(update.request_id)
            raise OmniClientError("No active input stream for request turn")
        self.pool.append_text.side_effect = cancel_while_appending
        self.assertFalse(await route_native_append(router, 3, self.req, Append([1], False)))
        router._handle_forward_failure.assert_not_awaited()

    async def test_unknown_failure_and_resident_scope_are_not_swallowed(self):
        router = self.router_for_append()
        for exc in (OmniClientError("No active input stream for request other"),
                    OmniClientError("unrelated invalid input"), RuntimeError("engine dead"),
                    asyncio.CancelledError()):
            self.pool.append_text.side_effect = exc
            with self.assertRaises(type(exc)):
                await route_native_append(router, 3, self.req, Append([1], False))
        router.plugin.capabilities = lambda **kw: NS(supports_core_resumable_request=True)
        self.pool.append_text.side_effect = OmniClientError("No active input stream for request turn")
        with self.assertRaises(OmniClientError):
            await route_native_append(router, 3, self.req, Append([1], False))
        router._handle_forward_failure.assert_not_awaited()


class PinnedNativeAppendTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_native_scheduler_router_and_runner_across_two_sessions(self):
        """Run the pinned methods rather than translating their exception contract.

        CPU CI can run the other fixtures without vLLM. The Native image build
        (and OMNI_TTS_PINNED_SOURCE locally) runs this extracted-method test
        against the actual patched package without GPU imports.
        """
        import ast
        from pathlib import Path
        from importlib.util import find_spec
        from typing import cast
        from unittest.mock import patch
        root = os.environ.get("OMNI_TTS_PINNED_SOURCE")
        if not root:
            spec = find_spec("vllm_omni")
            if spec is None or not spec.origin:
                self.skipTest("pinned Native package not installed")
            root = str(Path(spec.origin).parent)
        root = Path(root)
        from vllm_omni.errors import OmniClientError as NativeClientError

        def methods(path, *names):
            tree = ast.parse((root / path).read_text())
            results = []
            for name in names:
                found = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                         and n.name == name]
                self.assertEqual(len(found), 1, (path,name))
                results.append(found[0])
            return results

        def native_class(name, base, body, **values):
            cls = ast.ClassDef(name=name,bases=[ast.Name(id="Base",ctx=ast.Load())],
                               keywords=[],body=body,decorator_list=[],type_params=[])
            module = ast.Module(body=[ast.ImportFrom(module="__future__",names=[ast.alias(name="annotations")],level=0),
                                      cls],type_ignores=[])
            scope = {"Base":base,**values}
            exec(compile(ast.fix_missing_locations(module), "<pinned native methods>", "exec"),scope)
            return scope[name]

        update_cls = NS
        scheduler_cls = native_class("Scheduler",object,
            methods("core/sched/omni_ar_scheduler.py","append_text"))
        core_cls = native_class("Core",object,
            methods("engine/stage_engine_core_proc.py","omni_append_text"),
            TextInputUpdate=update_cls,msgspec=NS(ValidationError=ValueError))
        client_cls = native_class("Client",object,
            methods("engine/stage_engine_core_client.py","append_text_async"),
            cast=cast,AsyncMPClient=object,OmniClientError=NativeClientError)
        pool_cls = native_class("StagePool",object,
            methods("engine/stage_pool.py","append_text"),StageUnavailableError=RuntimeError)

        class BaseRouter:
            async def _route_output(self, stage, replica, output, req, metrics):
                self.routed.append(req.request_id)
        router_cls = native_class("Router",BaseRouter,
            methods("engine/duplex_orchestrator.py","_route_output","_handle_forward_failure"),
            duplex_is_auxiliary_request=lambda rid:False)
        runner_cls = native_class("Runner",object,
            methods("engine/duplex/session/runner.py","on_stage_failure"),
            DuplexSessionState=NS(CLOSED="closed"),
            settle_response_runtime=lambda *a,**kw:None)

        scheduler=scheduler_cls()
        scheduler.requests={}
        scheduler._model_input_streams={}
        core=core_cls()
        core.scheduler=scheduler
        client=client_cls()
        gate=asyncio.Event()
        pending=asyncio.Event()
        wait_for={"a-old","a-stale"}
        async def utility(method, update):
            self.assertEqual(method,"omni_append_text")
            if update.request_id in wait_for:
                pending.set()
                await gate.wait()
            return core.omni_append_text(update)
        client.call_utility_async=utility
        pool=pool_cls()
        pool.stage_type="ar"
        pool.clients=[client]
        pool.get_bound_replica_id=lambda rid:0
        pool._llm_client=lambda index:client
        router=router_cls()
        router.stage_pools={3:pool}
        router.duplex_session_config=NS(max_sessions=4)
        router.plugin=NS(plan_partial_stage_output=lambda *a:Append([1],False),
                         capabilities=lambda **kw:NS(supports_core_resumable_request=False))
        router.request_states={}
        router.routed=[]
        router._cfg_tracker=NS(cleanup_parent=lambda rid:[])
        retired, submitted, owners = [], [], {}

        def make_runner(session_id):
            runner=runner_cls()
            events=[]
            runner.session=NS(session_id=session_id,state="open",epoch=1,
                capabilities=NS(supports_core_resumable_request=False),
                active_request_id=None,active_response_id=None,
                is_draining_request=lambda rid:False,
                playback_for_response=lambda rid:NS(as_dict=lambda:{}),
                release_zero_audio_response=lambda rid:None)
            def end_response(**kw):
                self.assertEqual(kw,{"commit_text":False,"seal_status":"failed"})
                runner.session.active_response_id=None
                runner.session.active_request_id=None
            runner.session.end_response=end_response
            runner.memory=NS(on_error=lambda *a:False)
            runner._semantic_interrupt=NS(offer_error=lambda *a:False)
            runner._retire_pending_function_output=lambda:True
            runner._emit_error=lambda code,message:events.append(("error",code))
            runner.emit=lambda event:events.append(("done",event["response_id"],event["status"],event["status_details"]["reason"]))
            runner.plugin=router.plugin
            return runner,events

        a,a_events=make_runner("session-a")
        b,b_events=make_runner("session-b")
        def make_request(runner,rid,stream=True):
            req=NS(request_id=rid,session_id=runner.session.session_id,session_owned=True,
                   skip_legacy_stage_forward=False)
            owners[rid]=runner
            router.request_states[rid]=req
            runner.session.active_request_id=rid
            runner.session.active_response_id=rid+"-response"
            scheduler.requests[rid]=NS(is_finished=lambda:False)
            if stream:
                scheduler._model_input_streams[rid]=NS(append=lambda tokens,final:submitted.append(rid))
            return req
        async def cleanup(ids,**kw):
            self.assertTrue(kw["abort"])
            self.assertFalse(kw["release_owners"])
            retired.extend(ids)
            for rid in ids:
                router.request_states.pop(rid,None)
                scheduler.requests.pop(rid,None)
                scheduler._model_input_streams.pop(rid,None)
        router._cleanup_request_ids=cleanup
        router.session_manager=NS(runner_for_request_id=owners.get)
        async def send(req):
            await router._route_output(2,0,NS(),req,None)

        with patch.dict(sys.modules,{"vllm_omni.engine.messages":NS(TextInputUpdate=update_cls)}):
            bad=make_request(a,"a-old")
            parallel=make_request(b,"b-turn")
            # A is in the utility await. B can complete its distinct append;
            # its next turn has independent scheduler and response identity.
            first=asyncio.create_task(send(bad))
            await asyncio.wait_for(pending.wait(),1)
            await send(parallel)
            second=make_request(b,"b-next")
            scheduler._model_input_streams.pop("a-old")
            gate.set()
            await first
            self.assertEqual(a_events,[
                ("error","native_tts_input_stream_closed"),
                ("done","a-old-response","failed","native_tts_input_stream_closed")])
            self.assertFalse(b_events)
            self.assertEqual(retired,["a-old"])
            await send(second)
            await send(make_request(a,"a-next"))
            # Cancellation/VAD changes A's ownership during a later utility
            # call. The same real native rejection may retire only its old
            # state; it must not fail A's new response or B's current turn.
            stale=make_request(a,"a-stale")
            gate.clear()
            pending.clear()
            old=asyncio.create_task(send(stale))
            await asyncio.wait_for(pending.wait(),1)
            current=make_request(a,"a-new")
            scheduler._model_input_streams.pop("a-stale")
            gate.set()
            await old
            await send(current)
            self.assertEqual(len(a_events),2)
            self.assertFalse(b_events)
            self.assertEqual(retired,["a-old","a-stale"])
            self.assertEqual(submitted,["b-turn","b-next","a-next","a-new"])
            self.assertEqual(router.routed,submitted)
            self.assertEqual(a.session.active_request_id,"a-new")
            self.assertEqual(b.session.active_request_id,"b-next")
