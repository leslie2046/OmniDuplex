import asyncio
import unittest
from dataclasses import dataclass
from types import SimpleNamespace as Box
from uuid import uuid4
from unittest.mock import AsyncMock, Mock, patch

from omniduplex_native.api_asr_routes import ASR_INFO
from omniduplex_native.patch_console_output_modes import (
    ACK as OUTPUT_ACK, METADATA_ID, OUTPUT_ONLY, RUNTIME as OUTPUT_RUNTIME, apply_output_only,
)
from omniduplex_native.semantic_interrupt import Effect, Verdict
from omniduplex_native.semantic_interrupt_native_port import NativeBindings
from omniduplex_native.semantic_interrupt_runner import PREFLIGHT_EVENT, RUNTIME, RunnerSemanticInterrupt


@dataclass
class OutputConfig:
    modalities: list
    model: str = "nativecascade"

    def with_output_capabilities(self, capabilities):
        if not capabilities:
            raise ValueError("unsupported output")
        return self

    @property
    def resolved_modalities(self):
        return self.modalities


class RunnerSemanticInterruptTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = []
        self.preflight_events = []
        self.ready = asyncio.Queue()
        self.verdict = "YES"
        self.entered_judge = asyncio.Event()
        self.release_judge = asyncio.Event()
        self.session = Box(
            active_response_id="resp-old", last_response_id="resp-old", epoch=3, config_revision=1,
            config_generation=1, fence="old-fence", session_id="native", request_resources={},
            capabilities=Box(chunk_period_ms=1000), runtime_config={RUNTIME: True, OUTPUT_RUNTIME: True},
            config=OutputConfig(["text", "audio"]), playback=object(),
            as_public_dict=lambda: {OUTPUT_ACK: True, OUTPUT_ONLY: True,
                                    "omniduplex_semantic_interrupt": True, "id": "native"},
            history_for_prompt=lambda: ((), ()), user_source_ids_for_items=lambda _: (),
            release_input_bytes=Mock(), update_input_transcript=Mock(return_value=True),
            input_audio_part=Mock(return_value={"type": "audio_url"}),
        )
        self.session.reserve_stage_request = lambda stage, id_, **_kwargs: self.session.request_resources.update(
            { (stage, id_): Box(submitted=False) }
        )
        self.helper = Box(assistant_playback_active=Mock(return_value=False),
                          audio_committed_payload=lambda _, **event: {"type": "input.committed", **event},
                          commit_audio_input=Mock(),
                          overlap_decision_event=lambda _, event: event)
        self.stage = Box(stage_count=5, ensure_request=Mock(), submit=AsyncMock(side_effect=self.submit),
                         cleanup=AsyncMock())
        self.runner = Box(
            run=Box(closing=False), session=self.session, _input_clock=None, _barge_in_for_overlap=self.stop,
            emit=lambda event: (self.preflight_events.append(event) if event["type"] == PREFLIGHT_EVENT else self.events.append(event["type"])),
            _emit_events=lambda events: self.events.extend(events),
            _emit_error=Mock(), _start_append=AsyncMock(side_effect=lambda payload, **_: self.events.append(("llm", payload))),
            model_state=Box(speech_since_commit=True, input_since_commit=True, audio_buffer=Box(
                prepare_commit=Mock(return_value=Box(
                    payload={"audio": "unexposed", "is_speech": True}, byte_count=640,
                    commit=Mock(), rollback=Mock(),
                )),
            )),
            plugin=Box(judge=1, prepare_prompt_config=lambda history, **_: history,
                       semantic_asr_prompt=lambda audio: {"audio": audio["audio"]},
                       semantic_judge_prompt=lambda transcript, history: {"transcript": transcript, "history": history},
                       semantic_asr_text=lambda output: output, semantic_judge_text=lambda output: output,
                       semantic_judge_labels=lambda: ("YES", "NO")),
        )
        self.runner.ctx = Box(session=self.session, run=self.runner.run, stage_port=self.stage, manager=Box(
            sampling_params_for=Mock(return_value=[1, 2, 3, 4, 5]), register_request=Mock(),
            unregister_request=Mock(),
        ))
        bind = NativeBindings(lambda fence, role: f"{fence}:{role}", Box, lambda context, prompt, **kwargs: Box(
            context=context, prompt=prompt, **kwargs,
        ))
        def bindings(_cls):
            return bind
        self.pinned = patch.object(NativeBindings, "pinned", classmethod(bindings))
        self.pinned.start()
        self.addCleanup(self.pinned.stop)
        self.bridge = RunnerSemanticInterrupt(self.runner, self.helper,
                                              lambda kind, payload: self.ready.put_nowait((kind, payload)))

    def text_fixture(self, policy):
        from omniduplex_native.semantic_interrupt_text import TEXT_POLICY
        s, r = self.session, self.runner
        s.runtime_config = {TEXT_POLICY: policy}
        s.config.overlap_policy = "listen_only"
        s.capabilities.supports_text_only_turn = True
        s.history_for_prompt = lambda: (({"role": "user", "content": "下一问😊"},), ("typed",))
        s.user_source_ids_for_items = lambda ids: tuple(7 for _ in ids)
        s.pending_user_source_ids = Mock(return_value=(7,))
        s.unanswered_user_items = lambda: len(s.pending_user_source_ids())
        s.reset_unanswered_user_items = Mock(side_effect=lambda: setattr(s.pending_user_source_ids, "return_value", ()))
        r.plugin.plugin_id = "omniduplex_cascade"
        r._background_tasks = set()
        r.memory = Mock()
        r.tasks = Box(append_tasks=set())
        r.model_state.committed_audio_payload = None
        r._start_response_from_committed_audio = AsyncMock()
        r._apply_response_create_options = Mock(return_value=None)
        r._semantic_interrupt = self.bridge
        self.helper.response_in_progress = lambda s, t: bool(self.bridge.response_id())
        self.create = {"type": "response.create", "response": {}, "realtime_event_id": "create-1"}
        return self.bridge.text

    async def test_text_barge_stops_once_before_new_reply(self):
        text = self.text_fixture("barge_in_on_speech")
        self.assertTrue(await text.accept(self.create))
        self.assertEqual(self.events[0], ("cancel", "resp-old"))
        await text.release()
        await text.release()
        self.runner._start_response_from_committed_audio.assert_awaited_once_with(event_id="create-1")
        self.stage.submit.assert_not_called()

    async def test_text_consecutive_creates_during_playback(self):
        for policy in ("listen_only", "semantic_interrupt"):
            with self.subTest(policy=policy):
                text = self.text_fixture(policy)
                self.session.active_response_id = "resp-old"
                history = []
                ids = []
                self.session.history_for_prompt = lambda: (tuple(history), tuple(ids))
                self.session.user_source_ids_for_items = lambda keys: tuple(ids.index(k) + 1 for k in keys)
                previous = None
                with patch.object(text, "_judge", new_callable=AsyncMock) as judge:
                    for i in range(1, 4):
                        history.append({"role": "user", "content": str(i)})
                        ids.append(f"item-{i}")
                        self.session.pending_user_source_ids.return_value = tuple(range(1, i + 1))
                        await text.release()  # item.create precedes response.create
                        self.assertTrue(await text.accept({**self.create, "realtime_event_id": f"create-{i}"}))
                        self.assertEqual(text.pending.input_id, ids[-1])
                        if previous:
                            await text.decide(previous, Verdict.NO)
                            self.assertEqual(self.session.active_response_id, "resp-old")
                            self.session.reset_unanswered_user_items.assert_not_called()
                        previous = text.pending
                    if policy == "semantic_interrupt":
                        await text.task
                        judge.assert_awaited_once_with(previous, "1\n2\n3")
                        await text.decide(previous, Verdict.YES)
                    else:
                        judge.assert_not_called()
                self.runner._start_response_from_committed_audio.assert_not_called()
                self.assertEqual(self.session.active_response_id, None if policy == "semantic_interrupt" else "resp-old")
                self.session.active_response_id = None
                await text.release()
                await text.release()
                self.runner._start_response_from_committed_audio.assert_awaited_once_with(event_id="create-3")

    async def test_text_ignore_identifies_only_the_unanswered_group(self):
        text = self.text_fixture("semantic_interrupt")
        self.session.pending_user_source_ids.return_value = (7, 8)
        self.session.history_for_prompt = lambda: (
            tuple({"role": "user", "content": "嗯"} for _ in range(3)), ("6", "7", "8"))
        self.session.user_source_ids_for_items = lambda ids: tuple(map(int, ids))
        with patch.object(text, "_judge", new_callable=AsyncMock):
            await text.accept(self.create)
            await text.task
            await text.decide(text.pending, Verdict.NO)
        self.assertEqual(self.events[-1]["input_item_id"], "8")
        self.assertEqual(self.events[-1]["ignored_input_item_ids"], ["7", "8"])
        self.assertEqual(self.events[-1]["reason"], "text_listen")

    async def test_text_deleted_while_queued(self):
        text = self.text_fixture("listen_only")
        await text.accept(self.create)
        self.session.pending_user_source_ids.return_value = ()
        await text.release()
        self.assertIsNone(text.pending)
        self.assertEqual(self.events[-1]["reason"], "text_cancelled")
        self.runner._start_response_from_committed_audio.assert_not_called()

    async def test_text_new_item_cannot_be_consumed_by_an_older_create(self):
        text = self.text_fixture("listen_only")
        await text.accept(self.create)
        self.session.pending_user_source_ids.return_value = (7, 8)
        self.session.active_response_id = None
        await text.release()
        self.assertEqual(self.events[-1]["reason"], "text_cancelled")
        self.session.reset_unanswered_user_items.assert_not_called()
        self.runner._start_response_from_committed_audio.assert_not_called()

    async def test_text_timeout_queues_without_stopping(self):
        text = self.text_fixture("semantic_interrupt")
        self.runner.ctx.manager.sampling_params_for.return_value[1] = Mock()
        self.runner.plugin.semantic_judge_prompt = Mock(return_value={})
        async def hang(op):
            await asyncio.Event().wait()
        self.stage.submit.side_effect = hang
        with (patch("omniduplex_native.semantic_interrupt_text.DEADLINE_S", 0.05),
              self.assertLogs("vllm.omniduplex.semantic_interrupt_text", "WARNING") as logs):
            await text.accept(self.create)
            _, data = await asyncio.wait_for(self.ready.get(), 2)
        self.assertNotIn("下一问", str(logs.output))
        await text.decide(**data)
        self.assertEqual(self.events[-1]["reason"], "text_fallback")
        self.assertEqual(self.session.active_response_id, "resp-old")
        self.session.active_response_id = None
        await text.release()
        self.runner._start_response_from_committed_audio.assert_awaited_once()

    async def test_text_confirmed_submit_without_completion_is_not_a_full_duration(self):
        text = self.text_fixture("semantic_interrupt")
        async def acknowledge(op):
            return op.context
        self.stage.submit.side_effect = acknowledge
        with (patch("omniduplex_native.semantic_interrupt_text.DEADLINE_S", 0.05),
              self.assertLogs("vllm.omniduplex.semantic_interrupt_text", "WARNING")):
            await text.accept(self.create)
            _, data = await asyncio.wait_for(self.ready.get(), 2)
            await text.decide(**data)
        [event] = self.preflight_events
        self.assertEqual(event["text_outcome"], "fallback")
        self.assertEqual(event["requests"][0]["stages"], {"1":{"omni_observed_submit_ms":0}})
        self.assertEqual(self.events[-1]["reason"], "text_fallback")
        self.assertEqual(self.session.active_response_id, "resp-old")

    async def test_text_capture_has_same_request_ref_and_is_opt_in(self):
        from omniduplex_native.stage_io import ENABLED, PROMPT_FIELDS, WIRE, fields
        text = self.text_fixture("semantic_interrupt")
        self.session.runtime_config[ENABLED] = True
        self.runner.plugin.semantic_judge_prompt = Mock(return_value={PROMPT_FIELDS:fields(("输入", "测试"))})
        async def submit(op):
            c = op.context
            self.bridge.offer_output(c.request_id, stage_id=1, fence=c.fence, finished=True, output="NO")
            return c
        self.stage.submit.side_effect = submit
        self.assertTrue(await text.accept(self.create))
        _, data = await asyncio.wait_for(self.ready.get(), 2)
        await text.decide(**data)
        self.assertTrue(self.runner.plugin.semantic_judge_prompt.call_args.kwargs["capture"])
        [event] = self.preflight_events
        [io] = event["metadata"]["vllm_omni"][WIRE]
        self.assertEqual(io["request_ref"], event["requests"][0]["request_ref"])
        self.assertEqual(io["stage_id"], "1")
        self.assertEqual(io["fields"], fields(("输入", "测试"), ("输出 · 判定结果", "NO")))
        self.assertNotIn("测试", str(event["requests"]))

    async def judge_text(self, reply, *, stale=False, idle=False, drained=False, expired=False, response_changed=False, probe_expired=False):
        text = self.text_fixture("semantic_interrupt")
        if idle:
            self.session.active_response_id = None
        self.runner.plugin.semantic_judge_prompt = Mock(return_value={"kind": "reply"})
        async def submit(op):
            c = op.context
            self.assertEqual(c.stage_id, 1)
            self.assertEqual(op.prompt, {"kind": "reply"})
            self.assertTrue(self.bridge.offer_output(c.request_id, stage_id=c.stage_id, fence=c.fence,
                                                    finished=True, output=reply))
            return c
        self.stage.submit.side_effect = submit
        self.assertTrue(await text.accept(self.create))
        self.assertTrue(await text.accept(self.create))
        self.assertEqual(self.events[0]["reason"], "text_judging")
        self.assertEqual(self.events[0]["input_item_id"], "typed")
        kind, data = await asyncio.wait_for(self.ready.get(), 2)
        self.assertEqual(kind, "semantic_text_verdict")
        self.stage.submit.assert_awaited_once()
        self.assertIsNone(self.bridge.early_port)
        self.assertIsNone(self.bridge.early)
        self.assertIn("auxiliary-semantic-text-", self.stage.submit.await_args.args[0].context.request_id)
        self.runner.plugin.semantic_judge_prompt.assert_called_once_with(
            "下一问😊", ({"role": "user", "content": "下一问😊"},))
        if drained:
            self.session.active_response_id = None
        if stale:
            self.session.epoch += 1
            self.session.active_response_id = "resp-next"
        if response_changed:
            self.session.active_response_id = "resp-next"
        if expired:
            if probe_expired:
                data["probe_finished_at"] = data["turn"].deadline + .005
            with patch("omniduplex_native.semantic_interrupt_text.monotonic", return_value=data["turn"].deadline + .01):
                await text.decide(**data)
        else:
            await text.decide(**data)
        self.assertFalse(text.ports)
        if stale or response_changed:
            self.assertEqual(self.preflight_events, [])
        else:
            [event] = self.preflight_events
            self.assertEqual(event["input_item_id"], "typed")
            self.assertEqual(event["text_outcome"], "fallback" if expired or reply not in ("YES", "NO")
                             else "reply" if reply == "YES" else "ignore")
            [request] = event["requests"]
            self.assertEqual(list(request["stages"]), ["1"])
            self.assertGreaterEqual(request["submit_age_ms"], request["stages"]["1"]["omni_observed_finish_ms"])
            self.assertNotIn("下一问", str(event))
            self.assertNotIn("metadata", event)
        late = "old.r.auxiliary-semantic-text-" + uuid4().hex
        self.assertTrue(self.bridge.offer_error(late))
        self.assertFalse(self.bridge.offer_error("ordinary-response"))
        await text.release()
        return text

    async def test_text_immediate_reply(self):
        await self.judge_text("YES")
        self.assertIn(("cancel", "resp-old"), self.events)
        self.runner._start_response_from_committed_audio.assert_awaited_once()

    async def test_text_keep_without_reply(self):
        await self.judge_text("NO")
        self.assertEqual(self.session.active_response_id, "resp-old")
        self.assertEqual(self.events[-1]["reason"], "text_listen")
        self.assertEqual(self.events[-1]["input_item_id"], "typed")
        self.session.reset_unanswered_user_items.assert_called_once()
        self.runner._start_response_from_committed_audio.assert_not_called()
        self.assertNotIn(("cancel", "resp-old"), self.events)

    async def test_idle_semantic_text_yes(self):
        await self.judge_text("YES", idle=True)
        self.assertNotIn(("cancel", "resp-old"), self.events)
        self.runner._start_response_from_committed_audio.assert_awaited_once()

    async def test_text_yes_when_old_reply_finishes_during_judge(self):
        await self.judge_text("YES", drained=True)
        self.assertNotIn(("cancel", "resp-old"), self.events)
        self.runner._start_response_from_committed_audio.assert_awaited_once()

    async def test_idle_semantic_text_no(self):
        await self.judge_text("NO", idle=True)
        self.assertEqual(self.events[-1]["reason"], "text_listen")
        self.assertIsNone(self.events[-1]["response_id"])
        self.session.reset_unanswered_user_items.assert_called_once()
        self.runner._start_response_from_committed_audio.assert_not_called()

    async def test_text_unknown_or_stale_verdict_cannot_stop_or_discard(self):
        with self.assertLogs("vllm.omniduplex.semantic_interrupt_text", "WARNING") as logs:
            await self.judge_text("PRIVATE_RESULT_NOT_A_LABEL")
        self.assertEqual(len(logs.output), 1)
        self.assertIn("cause=unknown_verdict budget=remaining_", logs.output[0])
        self.assertNotIn("PRIVATE_RESULT", logs.output[0])
        self.assertNotIn("下一问", logs.output[0])
        self.assertEqual(self.events[-1]["reason"], "text_fallback")
        self.assertEqual(self.session.active_response_id, "resp-old")
        self.session.reset_unanswered_user_items.assert_not_called()

    async def test_text_stale_verdict(self):
        with self.assertLogs("vllm.omniduplex.semantic_interrupt_text", "WARNING") as logs:
            await self.judge_text("YES", stale=True)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("cause=owner_changed", logs.output[0])
        self.assertNotIn("resp-next", logs.output[0])
        self.assertEqual(self.events[-1]["reason"], "text_fallback")
        self.assertEqual(self.session.active_response_id, "resp-next")
        self.session.reset_unanswered_user_items.assert_not_called()

    async def test_text_expired_yes_logs_fallback_not_reply(self):
        with self.assertLogs("vllm.omniduplex.semantic_interrupt_text", "WARNING") as logs:
            await self.judge_text("YES", expired=True)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("cause=deadline_expired budget=expired probe_budget=within", logs.output[0])
        self.assertEqual(self.events[-1]["reason"], "text_fallback")
        self.assertNotIn(("cancel", "resp-old"), self.events)
        self.runner._start_response_from_committed_audio.assert_not_called()
        self.session.reset_unanswered_user_items.assert_not_called()

    async def test_text_probe_finished_after_deadline_logs_boundary(self):
        with self.assertLogs("vllm.omniduplex.semantic_interrupt_text", "WARNING") as logs:
            await self.judge_text("YES", expired=True, probe_expired=True)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("cause=deadline_expired budget=expired probe_budget=expired", logs.output[0])
        self.assertEqual(self.events[-1]["reason"], "text_fallback")
        self.assertNotIn(("cancel", "resp-old"), self.events)
        self.runner._start_response_from_committed_audio.assert_not_called()
        self.session.reset_unanswered_user_items.assert_not_called()

    async def test_text_response_changed_logs_fallback_not_reply(self):
        with self.assertLogs("vllm.omniduplex.semantic_interrupt_text", "WARNING") as logs:
            await self.judge_text("NO", response_changed=True)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("cause=response_changed", logs.output[0])
        self.assertEqual(self.events[-1]["reason"], "text_fallback")
        self.assertEqual(self.session.active_response_id, "resp-next")
        self.session.reset_unanswered_user_items.assert_not_called()
        self.runner._start_response_from_committed_audio.assert_not_called()

    async def test_text_fallback_reaches_vllm_console_handler(self):
        import io
        import logging
        from omniduplex_native import semantic_interrupt_text as module

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setLevel(logging.INFO)
        # Model the upstream vLLM DEFAULT_LOGGING_CONFIG: a configured
        # vllm console handler, propagate=False, other loggers not disabled.
        # No console handler on root. A root NullHandler also makes it
        # impossible to pass through logging.lastResort by accident.
        vllm = logging.getLogger("vllm")
        root = logging.getLogger()
        self.assertEqual(module.log.name, "vllm.omniduplex.semantic_interrupt_text")
        with (patch.object(vllm, "handlers", [handler]),
              patch.object(vllm, "propagate", False),
              patch.object(vllm, "level", logging.INFO),
              patch.object(root, "handlers", [logging.NullHandler()]),
              patch.object(module.log, "handlers", []),
              patch.object(module.log, "propagate", True),
              patch.object(module.log, "level", logging.NOTSET)):
            await self.judge_text("PRIVATE_UNRECOGNIZED_VERDICT")
        lines = stream.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("text overlap judge fallback cause=unknown_verdict", lines[0])
        self.assertNotIn("PRIVATE_UNRECOGNIZED_VERDICT", lines[0])
        self.assertNotIn("下一问", lines[0])
        self.assertEqual(self.events[-1]["reason"], "text_fallback")
        self.runner._start_response_from_committed_audio.assert_not_called()
        self.session.reset_unanswered_user_items.assert_not_called()

    async def test_text_pinned_create_during_playback_and_idle(self):
        import ast
        import os
        from pathlib import Path
        root = os.environ.get("OMNI_WIRE_PINNED_SOURCE")
        if not root:
            self.skipTest("requires patched Native source")
        path = Path(root) / "engine/duplex/session/runner.py"
        methods = [node for node in ast.walk(ast.parse(path.read_text()))
                   if isinstance(node, ast.AsyncFunctionDef) and node.name in
                   {"_on_commit", "_start_response_from_committed_audio"}]
        scope = {"helpers": self.helper}
        exec(compile(ast.Module(body=methods, type_ignores=[]), str(path), "exec"), scope)
        text = self.text_fixture("listen_only")
        for method in methods:
            setattr(self.runner, method.name, scope[method.name].__get__(self.runner))
        self.session.active_response_id = None
        # Run the actual ACK gate rather than synthesizing a "busy" error.
        methods = [node for node in ast.parse(path.with_name("helpers.py").read_text()).body
                   if isinstance(node, ast.FunctionDef) and node.name in
                   {"assistant_playback_active", "response_in_progress"}]
        scope.update(DuplexPlaybackCommitPolicy=Box(ACK_ONLY=Box(value="ack_only")),
                     DuplexEngineSession=object, DuplexSessionTasks=object)
        exec(compile(ast.Module(body=methods, type_ignores=[]), "helpers.py", "exec"), scope)
        for method in methods:
            setattr(self.helper, method.name, scope[method.name])
        self.runner.tasks.active_response_task = None
        self.runner.tasks.has_response_bound_append_tasks = lambda: False
        self.session.config.playback_commit_policy = "ack_only"
        self.session.playback = Box(sent_ms=2500, committed_ms=1900)
        await self.runner._on_commit(self.create)
        self.assertEqual(self.events[-1]["reason"], "text_queued")
        await text.release()
        self.session.playback.committed_ms = 2499
        await text.release()
        self.session.playback.committed_ms = 2500
        self.runner.tasks.append_tasks.add("retiring")
        await text.release()
        self.runner._start_append.assert_not_called()
        self.runner.tasks.append_tasks.clear()
        await text.release()
        await text.release()
        self.runner._start_append.assert_awaited_once_with(
            {"type": "conversation", "_cascade_typed_sources": (7,)},
            final=True, precreate_response=True, unanswered_source_ids=(7,))
        self.runner._emit_error.assert_not_called()
        # Idle input proceeds within the same command, without any extra mailbox or Judge pass.
        self.session.runtime_config = {}
        self.session.pending_user_source_ids.return_value = (8,)
        await self.runner._on_commit(self.create)
        self.assertEqual(self.runner._start_append.await_count, 2)
        self.stage.submit.assert_not_called()
        self.assertIsNone(text.pending)
        # Exercise the patched response.create entrypoint for semantic mode at
        # genuine idle, and then with a generated-but-not-yet-played reply.
        from omniduplex_native.semantic_interrupt_text import TEXT_POLICY
        self.session.runtime_config = {TEXT_POLICY: "semantic_interrupt"}
        self.session.pending_user_source_ids.return_value = (7,)
        with patch.object(text, "_judge", new_callable=AsyncMock) as judge:
            await self.runner._on_commit(self.create)
            await text.task
            idle = text.pending
            self.assertIsNone(idle.response_id)
            judge.assert_awaited_once()
            await text.decide(idle, Verdict.NO)
            self.assertEqual(self.events[-1]["reason"], "text_listen")
            self.assertEqual(self.runner._start_append.await_count, 2)
            self.session.pending_user_source_ids.return_value = (7,)
            self.session.playback.committed_ms = 2400
            await self.runner._on_commit(self.create)
            await text.task
            playing = text.pending
            self.assertEqual(playing.response_id, "resp-old")
            await text.decide(playing, Verdict.NO)
            self.assertEqual(self.events[-1]["reason"], "text_listen")
            self.assertEqual(self.session.playback.committed_ms, 2400)
            self.assertNotIn(("cancel", "resp-old"), self.events)
            self.assertEqual(self.runner._start_append.await_count, 2)

    def early_fixture(self):
        from omniduplex_native.semantic_interrupt_runner import EarlyOwner
        self.session.runtime_config[ASR_INFO] = "signed-streaming-route"
        self.runner.model_state.audio_buffer.early_live = Mock(return_value=True)
        self.runner.out = Box(projector=Box(active_input_item_id="speech-1"))
        self.bridge.note_events([Box(wire_type="input_audio_buffer.speech_started", item_id="speech-1")])
        owner = EarlyOwner(self.bridge.owner(), "speech-1", "resp-old", 123, "signed-streaming-route")
        self.bridge.early = Box(is_current=Mock(return_value=True), reset=Mock(), observe=Mock())
        self.bridge.early_owner = owner
        return Box(owner=owner, revision=2, text="停一下")

    async def test_early_stop_preserves_input_and_final_judge_path(self):
        evidence = self.early_fixture()
        self.assertTrue(await self.bridge.early_stop(evidence))
        self.assertEqual(self.session.epoch, 4)
        self.assertEqual(self.events, [("cancel", "resp-old")])
        self.assertTrue(self.runner.model_state.speech_since_commit)
        self.assertTrue(self.runner.model_state.input_since_commit)
        self.assertEqual(self.runner.model_state.audio_buffer.prepare_commit.call_count, 0)
        self.assertEqual(self.bridge.speech.input_id, "speech-1")
        self.assertIsNone(self.bridge.speech.response_id)
        # Normal committed path remains responsible for ASR and Judge.
        self.assertFalse(self.bridge.commit({"type": "input_audio_buffer.commit"},
                                            input_id="speech-1", create_response=True))
        self.assertEqual(self.runner._start_append.await_count, 0)
        self.assertFalse(await self.bridge.early_stop(evidence))

    async def test_early_result_stale_or_retired_never_cancels_reply(self):
        for mutation in ("revision", "response", "stream", "clear", "commit"):
            with self.subTest(mutation=mutation):
                self.session.active_response_id = "resp-old"
                evidence = self.early_fixture()
                if mutation == "revision":
                    self.bridge.early.is_current.return_value = False
                elif mutation == "response":
                    self.session.active_response_id = "new-response"
                elif mutation == "stream":
                    self.runner.model_state.audio_buffer.early_live.return_value = False
                elif mutation == "clear":
                    self.bridge.invalidate()
                else:
                    self.bridge.retire_early("speech-1", 123)
                self.assertFalse(await self.bridge.early_stop(evidence))
                self.assertFalse(self.events)

    async def submit(self, operation):
        ctx = operation.context
        self.assertEqual(ctx.stage_id, ctx.final_stage_id)
        if ctx.stage_id == 1:
            self.entered_judge.set()
            self.assertEqual(operation.prompt["transcript"], "新问题")
            await self.release_judge.wait()
        self.bridge.offer_output(ctx.request_id, stage_id=ctx.stage_id, fence=ctx.fence,
                                 finished=True, output="新问题" if ctx.stage_id == 0 else self.verdict)
        return Box(stage_id=ctx.stage_id, request_id=ctx.request_id)

    async def stop(self, _payload, _decision):
        self.events.append(("cancel", self.session.active_response_id))
        self.session.active_response_id = None
        self.session.epoch += 1
        return True

    def start(self, id_="speech-1"):
        self.bridge.note_events([Box(wire_type="input_audio_buffer.speech_started", item_id=id_)])
        self.assertTrue(self.bridge.commit({"type": "input_audio_buffer.commit"}, input_id=id_, create_response=True))

    async def apply(self):
        self.release_judge.set()
        kind, payload = await asyncio.wait_for(self.ready.get(), 1)
        self.assertEqual(kind, "semantic_interrupt_verdict")
        return await self.bridge.coord.result(payload["result"])

    def switch_output(self, audio):
        request_id = "pg-" + str(uuid4())
        modes = ["text", "audio"] if audio else ["text"]
        previous = self.session.config
        runtime = self.session.runtime_config
        playback = self.session.playback
        generation = self.session.config_generation
        owner = self.bridge.owner()
        probe = self.bridge.coord.gate.pending
        retained = self.bridge.retained
        messages = []
        with patch.object(self.runner, "emit", messages.append):
            self.assertTrue(apply_output_only(self.runner, {
                "modalities": modes, "model": self.session.config.model,
                "metadata": {METADATA_ID: request_id, OUTPUT_ONLY: True},
            }, event_id=request_id))
        self.assertEqual(self.session.config.resolved_modalities, modes)
        self.assertIsNot(self.session.config, previous)
        self.assertIs(self.session.runtime_config, runtime)
        self.assertIs(self.session.playback, playback)
        self.assertEqual(self.session.config_generation, generation)
        self.assertEqual(self.bridge.owner(), owner)
        self.assertIs(self.bridge.coord.gate.pending, probe)
        self.assertIs(self.bridge.retained, retained)
        self.assertEqual(messages, [{"type": "session.updated", "session": {
            "id": "native", "modalities": modes, "metadata": {METADATA_ID: request_id},
            OUTPUT_ACK: True, OUTPUT_ONLY: True, "omniduplex_semantic_interrupt": True,
        }}])
        self.runner._emit_error.assert_not_called()

    async def test_output_off_preserves_old_audio_snapshot_and_inflight_yes(self):
        old_response = self.session.config
        self.start()
        await asyncio.wait_for(self.entered_judge.wait(), 1)
        self.switch_output(False)
        self.assertEqual(old_response.resolved_modalities, ["text", "audio"])
        self.assertEqual(self.session.active_response_id, "resp-old")
        self.assertEqual(self.events, ["input.committed"])
        self.assertIs(await self.apply(), Effect.REPLACE)
        self.runner._start_append.assert_awaited_once()
        self.assertEqual(self.session.config.resolved_modalities, ["text"])
        self.assertEqual(self.events.count(("cancel", "resp-old")), 1)

    async def test_output_back_on_while_no_preserves_the_old_text_response(self):
        self.switch_output(False)
        old_response = self.session.config
        self.start()
        await asyncio.wait_for(self.entered_judge.wait(), 1)
        self.verdict = "NO"
        self.switch_output(True)
        self.assertEqual(old_response.resolved_modalities, ["text"])
        self.assertIs(await self.apply(), Effect.RESTORE)
        self.assertEqual(self.session.active_response_id, "resp-old")
        self.assertEqual(self.session.config.resolved_modalities, ["text", "audio"])
        self.runner._start_append.assert_not_called()

    async def test_output_switch_during_managed_asr_timeout_does_not_cancel_old_reply(self):
        self.session.runtime_config[ASR_INFO] = "fixture-signed-route"
        started = asyncio.Event()
        async def recognize(*_args):
            started.set()
            await asyncio.Future()
        with (patch("omniduplex_native.api_asr_worker.committed_transcript", side_effect=recognize),
              patch("omniduplex_native.semantic_interrupt_runner.TIMEOUT_S", .10)):
            self.start()
            await asyncio.wait_for(started.wait(), 1)
            self.switch_output(False)
            _, payload = await asyncio.wait_for(self.ready.get(), 1)
            self.assertIs(await self.bridge.coord.result(payload["result"]), Effect.RESTORE)
        self.assertEqual(self.session.active_response_id, "resp-old")
        self.runner._start_append.assert_not_called()
        self.assertEqual(self.preflight_events,[])
        self.session.release_input_bytes.assert_called_once_with(640)

    async def test_output_switch_cannot_attach_to_stale_owner_after_disconnect(self):
        self.start()
        await asyncio.wait_for(self.entered_judge.wait(), 1)
        self.switch_output(False)
        self.runner.run.closing = True
        task = self.bridge.invalidate(restore=False)
        await asyncio.gather(task, return_exceptions=True)
        request_id = "pg-" + str(uuid4())
        self.assertTrue(apply_output_only(self.runner, {
            "modalities": ["text", "audio"], "metadata": {METADATA_ID: request_id, OUTPUT_ONLY: True},
        }, event_id=request_id))
        self.runner._emit_error.assert_called_once()
        self.assertEqual(self.session.config.resolved_modalities, ["text"])
        self.assertTrue(self.ready.empty())
        self.runner._start_append.assert_not_called()

    def test_invalid_output_update_cannot_mutate_routes_or_change_other_settings(self):
        request_id = "pg-" + str(uuid4())
        self.assertFalse(apply_output_only(self.runner, {"modalities": ["text"]}, event_id=request_id))
        valid = {"modalities": ["text"], "metadata": {METADATA_ID: request_id, OUTPUT_ONLY: True}}
        for payload, id_ in ((valid, "wrong"), ({**valid, "turn_detection": None}, request_id),
                             ({**valid, "modalities": ["audio"]}, request_id),
                             ({**valid, "extra_body": {"api": True}}, request_id)):
            with self.subTest(payload=payload, event=id_):
                self.assertTrue(apply_output_only(self.runner, payload, event_id=id_))
                self.assertEqual(self.session.config.resolved_modalities, ["text", "audio"])
        self.assertEqual(self.runner._emit_error.call_count, 4)

    async def test_yes_cancels_then_submits_one_owned_turn(self):
        self.start()
        await asyncio.wait_for(self.entered_judge.wait(), 1)
        self.assertEqual(self.events, ["input.committed"])
        self.assertIs(await self.apply(), Effect.REPLACE)
        self.assertEqual(self.events, ["input.committed", ("cancel", "resp-old"), "input.transcribed",
                                       ("llm", {"type": "semantic_interrupt", "realtime_item_id": "speech-1"})])
        self.assertEqual(self.stage.submit.await_count, 2)
        self.assertEqual([call.args[0].context.stage_id for call in self.stage.submit.await_args_list], [0,1])
        self.assertIsNone(self.bridge.early_port)
        self.assertIsNone(self.bridge.early)
        self.assertEqual(len(self.preflight_events),1)
        event=self.preflight_events[0]
        self.assertEqual(event["input_item_id"],"speech-1")
        self.assertEqual(event["epoch"],4)
        self.assertEqual([tuple(r["stages"]) for r in event["requests"]],[("0",),("1",)])
        self.assertNotIn("新问题",str(event))
        self.assertEqual(len({r["request_ref"] for r in event["requests"]}),2)
        self.assertEqual(self.session.request_resources, {})
        self.session.release_input_bytes.assert_called_once_with(640)

    async def test_no_restores_the_original_without_starting_llm(self):
        self.start()
        self.verdict = "NO"
        self.assertIs(await self.apply(), Effect.RESTORE)
        self.assertEqual(self.events, ["input.committed", {"action": "listen", "reason": "semantic_interrupt_restore",
                                                           "input_item_id": "speech-1", "response_id": "resp-old"}])
        self.helper.commit_audio_input.assert_not_called()
        self.assertEqual([call.args[0].context.stage_id for call in self.stage.submit.await_args_list], [0,1])
        self.assertIsNone(self.bridge.early_port)
        self.runner._start_append.assert_not_called()
        self.assertEqual(self.preflight_events,[])
        self.session.release_input_bytes.assert_called_once_with(640)

    async def test_old_drains_during_judge_new_reply_still_never_cancels(self):
        self.start()
        await asyncio.wait_for(self.entered_judge.wait(), 1)
        self.session.active_response_id = None
        self.assertIs(await self.apply(), Effect.NEW_REPLY)
        self.assertNotIn(("cancel", "resp-old"), self.events)
        self.runner._start_append.assert_awaited_once()

    async def test_reply_replaced_before_commit_is_never_a_target(self):
        self.bridge.note_events([Box(wire_type="input_audio_buffer.speech_started", item_id="speech-1")])
        self.session.active_response_id = "different-reply"
        self.assertTrue(self.bridge.commit({"type": "input_audio_buffer.commit"}, input_id="speech-1",
                                          create_response=True))
        self.assertEqual(self.events[-1]["response_id"], "resp-old")
        self.stage.submit.assert_not_called()
        self.runner._start_append.assert_not_called()

    async def test_clear_releases_probe_and_late_stage_cannot_cancel(self):
        self.start()
        await asyncio.wait_for(self.entered_judge.wait(), 1)
        task = self.bridge.invalidate()
        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.session.request_resources, {})
        self.assertTrue(self.ready.empty())
        self.session.release_input_bytes.assert_called_once_with(640)
        self.runner._start_append.assert_not_called()

    async def test_bound_api_asr_runs_once_and_only_yes_cancels(self):
        self.session.runtime_config[ASR_INFO] = "server-signed-route"
        with patch("omniduplex_native.api_asr_worker.committed_transcript",
                   new_callable=AsyncMock, return_value="新问题") as recognize:
            self.start()
            await asyncio.wait_for(self.entered_judge.wait(), 1)
            self.assertEqual(self.events, ["input.committed", "omniduplex.api_asr.observed",
                                           "omniduplex.api_asr.observed"])
            self.assertIs(await self.apply(), Effect.REPLACE)
            recognize.assert_awaited_once()
            self.assertEqual(recognize.await_args.args[0], "server-signed-route")
            self.assertEqual(recognize.await_args.args[1]["audio"], "unexposed")
        self.assertEqual(self.stage.submit.await_count, 1)
        self.assertEqual(self.stage.submit.await_args.args[0].context.stage_id, 1)
        self.assertEqual(len(self.preflight_events),1)
        asr,judge=self.preflight_events[0]["requests"]
        self.assertTrue(asr["stages"]["0"]["omni_api_asr_completed"])
        self.assertEqual(asr["stages"]["0"]["omni_api_asr_total_ms"],asr["stages"]["0"]["omni_observed_finish_ms"])
        self.assertEqual(tuple(judge["stages"]),("1",))
        self.runner._start_append.assert_awaited_once()
        self.session.release_input_bytes.assert_called_once_with(640)

    async def test_bound_api_asr_no_keeps_old_response_and_transcript_private(self):
        self.session.runtime_config[ASR_INFO] = "server-signed-route"
        self.verdict = "NO"
        with patch("omniduplex_native.api_asr_worker.committed_transcript",
                   new_callable=AsyncMock, return_value="新问题"):
            self.start()
            self.assertIs(await self.apply(), Effect.RESTORE)
        self.assertEqual(self.session.active_response_id, "resp-old")
        self.session.update_input_transcript.assert_not_called()
        self.runner._start_append.assert_not_called()
        self.assertEqual(self.preflight_events,[])
        self.session.release_input_bytes.assert_called_once_with(640)

    async def test_probe_timeout_cancels_bound_api_recognition_then_restores(self):
        self.session.runtime_config[ASR_INFO] = "server-signed-route"
        cancelled = asyncio.Event()

        async def recognize(*_args):
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        with (patch("omniduplex_native.api_asr_worker.committed_transcript", side_effect=recognize),
              patch("omniduplex_native.semantic_interrupt_runner.TIMEOUT_S", .10)):
            self.start()
            *_kind, payload = await asyncio.wait_for(self.ready.get(), 1)
            self.assertIs(await self.bridge.coord.result(payload["result"]), Effect.RESTORE)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.session.active_response_id, "resp-old")
        self.stage.submit.assert_not_called()
        self.runner._start_append.assert_not_called()
        self.assertEqual(self.preflight_events,[])
        self.session.release_input_bytes.assert_called_once_with(640)

    async def test_late_bound_api_result_is_ignored_when_route_changes(self):
        self.session.runtime_config[ASR_INFO] = "old-route"
        started, released = asyncio.Event(), asyncio.Event()

        async def recognize(*_args):
            started.set()
            await released.wait()
            return "旧请求"

        with patch("omniduplex_native.api_asr_worker.committed_transcript", side_effect=recognize):
            self.start()
            await asyncio.wait_for(started.wait(), 1)
            self.session.runtime_config[ASR_INFO] = "new-route"
            released.set()
            *_kind, payload = await asyncio.wait_for(self.ready.get(), 1)
            self.assertIs(await self.bridge.coord.result(payload["result"]), Effect.RESTORE)
        self.stage.submit.assert_not_called()
        self.runner._start_append.assert_not_called()
        self.assertEqual(self.preflight_events,[])
        self.session.release_input_bytes.assert_called_once_with(640)
