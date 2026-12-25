import asyncio
import unittest
from time import monotonic
from types import SimpleNamespace as Box
from unittest.mock import AsyncMock, Mock

from omniduplex_native.semantic_interrupt import Owner, SemanticInterruptGate, Verdict
from omniduplex_native.semantic_interrupt_native_port import NativeBindings, NativeSemanticProbeStages
from omniduplex_native.semantic_interrupt_probe import run_judge_preflight
from omniduplex_native.stage_io import ENABLED, PROMPT_FIELDS, fields


class NativePortUsesExactlyOneStageAtATime(unittest.IsolatedAsyncioTestCase):
    def setup_ctx(self):
        self.ctx = Box(
            run=Box(closing=False),
            stage_port=Box(stage_count=5, ensure_request=Mock(), submit=AsyncMock(), cleanup=AsyncMock()),
            session=Box(epoch=4, config_revision=2, config_generation=7, fence="duplex-fence",
                        session_id="session-123", request_resources={}),
            manager=Box(sampling_params_for=Mock(return_value=["asr", "judge", "llm", "talker", "codec"]),
                        register_request=Mock(), unregister_request=Mock()),
        )

        def reserve(stage_id, request_id, *, fence):
            self.assertEqual(fence, self.ctx.session.fence)
            self.ctx.session.request_resources[(stage_id, request_id)] = Box(submitted=False)

        self.ctx.session.reserve_stage_request = reserve
        self.bindings = NativeBindings(
            lambda fence, role: f"private:{fence}:{role}",
            Box,
            lambda context, prompt, **options: Box(context=context, prompt=prompt, **options),
        )
        self.adapter = NativeSemanticProbeStages(
            self.ctx, asr_stage=0, judge_stage=1, bindings=self.bindings,
            asr_prompt=lambda probe: {"capture": probe.input_id},
            judge_prompt=lambda probe, transcript: {"data": transcript},
            asr_text=lambda v: v, judge_text=lambda v: v,
        )
        self.gate = SemanticInterruptGate()
        self.probe = self.gate.begin(
            Owner(4, 2), request_id="probe-id", input_id="input-1",
            old_response_id="assistant-old", timeout_s=3, now=monotonic(),
        )

    async def test_only_owned_stage_terminal_unblocks_probe(self):
        self.setup_ctx()
        self.ctx.session.runtime_config = {ENABLED: True}
        self.adapter.judge_prompt = lambda probe, transcript: {
            PROMPT_FIELDS: fields(("输入", transcript), ("系统提示词", "actual judge prompt"))
        }

        async def submit(req):
            self.assertEqual(req.context.stage_id, req.context.final_stage_id)
            self.assertTrue(req.context.request_id.startswith("private:duplex-fence:auxiliary-semantic-"))
            stage, key = req.context.stage_id, req.context.request_id
            self.assertTrue(self.ctx.session.request_resources[(stage, key)].submitted)
            self.assertTrue(self.adapter.offer_output(
                key, stage_id=stage, fence="wrong", finished=True, output="NO",
            ))
            self.assertFalse(self.adapter.waiting[key].done.done())
            self.assertTrue(self.adapter.offer_output(
                key, stage_id=2, fence="duplex-fence", finished=True, output="NO",
            ))
            self.assertFalse(self.adapter.waiting[key].done.done())
            self.assertTrue(self.adapter.offer_output(
                key, stage_id=stage, fence="duplex-fence", finished=True,
                output="say something" if stage == 0 else "YES",
            ))
            return Box(request_id=key, stage_id=stage)

        ticks=iter([10.0,10.125,20.0,20.25])
        self.adapter.clock=lambda:next(ticks)
        self.ctx.stage_port.submit.side_effect = submit
        result = await run_judge_preflight(self.probe, self.adapter, yes_label="YES", no_label="NO")
        self.assertIs(result, Verdict.YES)
        self.assertEqual([call.args[0].context.stage_id for call in self.ctx.stage_port.submit.await_args_list], [0, 1])
        self.assertEqual(self.ctx.stage_port.cleanup.await_count, 2)
        self.assertEqual(self.ctx.manager.unregister_request.call_count, 2)
        self.assertEqual(self.ctx.session.request_resources, {})
        self.assertEqual(self.adapter.waiting, {})
        first,second=self.adapter.observations
        self.assertNotEqual(first["request_ref"],second["request_ref"])
        self.assertEqual(first["stages"],{"0":{"omni_observed_submit_ms":0,"omni_observed_finish_ms":125}})
        self.assertEqual(second["stages"],{"1":{"omni_observed_submit_ms":0,"omni_observed_finish_ms":250}})
        self.assertNotIn("private",str(self.adapter.observations))
        asr, judge = self.adapter.stage_io_observations
        self.assertEqual(asr["request_ref"], first["request_ref"])
        self.assertEqual(judge["request_ref"], second["request_ref"])
        self.assertEqual(asr["fields"], fields(("输入", "[音频]"), ("输出", "say something")))
        self.assertEqual(judge["fields"], fields(("输入", "say something"),
                                               ("系统提示词", "actual judge prompt"),
                                               ("输出 · 判定结果", "YES")))

    async def test_join_cancel_cleanup_without_releasing_other_requests(self):
        self.setup_ctx()
        entered = asyncio.Event()
        stale_key = (2, "assistant-owned")
        self.ctx.session.request_resources[stale_key] = Box(submitted=True)

        async def submit(req):
            entered.set()
            return Box(request_id=req.context.request_id, stage_id=req.context.stage_id)

        self.ctx.stage_port.submit.side_effect = submit
        task = asyncio.create_task(run_judge_preflight(self.probe, self.adapter, yes_label="YES", no_label="NO"))
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1)
        self.assertEqual(set(self.ctx.session.request_resources), {stale_key})
        self.ctx.stage_port.cleanup.assert_awaited_once()
        cleaned_ids = self.ctx.stage_port.cleanup.await_args.args[0]
        self.assertEqual(len(cleaned_ids), 1)
        self.assertNotIn("assistant-owned", cleaned_ids)

    async def test_skip_second_stage_on_revision_change(self):
        self.setup_ctx()

        async def submit(req):
            key = req.context.request_id
            self.ctx.session.config_revision += 1
            self.adapter.offer_output(key, stage_id=0, fence="duplex-fence", finished=True, output="text")
            return Box(request_id=key, stage_id=0)

        self.ctx.stage_port.submit.side_effect = submit
        result = await run_judge_preflight(self.probe, self.adapter, yes_label="YES", no_label="NO")
        self.assertIs(result, Verdict.UNKNOWN)
        self.ctx.stage_port.submit.assert_awaited_once()
        self.ctx.stage_port.cleanup.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
