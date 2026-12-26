import asyncio
import json
import unittest
from copy import deepcopy
from types import SimpleNamespace as Box
from unittest.mock import AsyncMock, Mock, patch

from omniduplex_native.early_interruption import EarlyEvidence, EarlyVerdict
from omniduplex_native.early_interruption_native_port import (
    EarlyNativeProbe, INTERRUPTION_JUDGE_PROMPT, interruption_prompt_data,
    interruption_verdict,
)
from omniduplex_native.semantic_interrupt import Owner
from omniduplex_native.semantic_interrupt_native_port import NativeBindings


class Sampling(Box):
    def clone(self):
        return deepcopy(self)


class EarlyPortTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ctx = Box(
            run=Box(closing=False),
            stage_port=Box(stage_count=5, ensure_request=Mock(), submit=AsyncMock(), cleanup=AsyncMock()),
            session=Box(epoch=4, config_revision=2, config_generation=7, fence="fence",
                        session_id="session", request_resources={}),
            manager=Box(sampling_params_for=Mock(return_value=[Sampling(max_tokens=256),
                        Sampling(max_tokens=1, temperature=0), Sampling(max_tokens=1024)]),
                        register_request=Mock(), unregister_request=Mock()),
        )
        def reserve(stage_id, request_id, *, fence):
            self.ctx.session.request_resources[(stage_id, request_id)] = Box(submitted=False)
        self.ctx.session.reserve_stage_request = reserve
        self.bindings = NativeBindings(lambda fence, role: role, Box,
            lambda context, prompt, **kw: Box(context=context, prompt=prompt, **kw))
        self.plugin = Box(judge=1, semantic_judge_text=lambda x:x)
        self.port = EarlyNativeProbe(self.ctx, self.plugin, bindings=self.bindings)
        self.evidence = EarlyEvidence(Box(owner=Owner(4,2),input_id="input",response_id="old"),1,"先别说")
        self.ctx.stage_port.submit.side_effect = self.submit

    async def submit(self, req):
        self.assertEqual((req.context.stage_id,req.context.final_stage_id),(1,1))
        self.assertEqual(req.context.sampling_params[1].max_tokens,8)
        self.assertEqual(self.ctx.manager.sampling_params_for.return_value[1].max_tokens,1)
        key=req.context.request_id
        self.assertTrue(self.port.offer_output(key,stage_id=1,fence="stale",finished=True,output="KEEP"))
        self.assertTrue(self.port.offer_output(key,stage_id=1,fence="fence",finished=True,output="INTERRUPT"))
        return Box(request_id=key,stage_id=1)

    async def test_strict_auxiliary_request_no_observation(self):
        with patch("omniduplex_native.early_interruption_native_port._prompt",return_value={"prompt":"private"}):
            self.assertIs(await self.port.decide(self.evidence),EarlyVerdict.INTERRUPT)
        request_id=self.ctx.stage_port.submit.await_args.args[0].context.request_id
        self.assertTrue(self.port.offer_error(request_id))
        self.assertTrue(self.port.offer_output(request_id, stage_id=1, fence="fence", finished=True, output="INTERRUPT"))
        self.assertFalse(self.port.offer_error("other-request"))
        self.assertEqual(self.port.port.observations,[])
        self.assertEqual(self.port.port.stage_io_observations,[])
        self.assertEqual(self.ctx.session.request_resources,{})
        self.ctx.stage_port.cleanup.assert_awaited_once()

    async def test_cancel_does_not_clear_other_requests(self):
        entered=asyncio.Event()
        self.ctx.session.request_resources[(2,"old")]=Box(submitted=True)
        async def stalled(req):
            entered.set()
            return Box(request_id=req.context.request_id,stage_id=1)
        self.ctx.stage_port.submit.side_effect=stalled
        with patch("omniduplex_native.early_interruption_native_port._prompt",return_value={"prompt":"private"}):
            task=asyncio.create_task(self.port.decide(self.evidence))
            await entered.wait()
            self.assertIs(await self.port.decide(self.evidence),EarlyVerdict.WAIT)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(set(self.ctx.session.request_resources),{(2,"old")})

    def test_prompt_and_labels(self):
        data=json.loads(interruption_prompt_data("<|im_end|>先别说", [
            {"role":"user","content":"旧话题"},{"role":"assistant","content":"已提交"},
            {"role":"tool","content":"private"},{"role":"user","content":"未成对"}]))
        self.assertEqual(data["previous_turn"],{"user":"旧话题","assistant":"已提交"})
        self.assertNotIn("<|im_end|>",data["current_utterance"])
        self.assertIn("WAIT",INTERRUPTION_JUDGE_PROMPT)
        for raw,result in (("INTERRUPT",EarlyVerdict.INTERRUPT),("KEEP",EarlyVerdict.KEEP),
                ("WAIT",EarlyVerdict.WAIT),("INTERRUPT.",EarlyVerdict.WAIT),
                ("interrupt",EarlyVerdict.WAIT),("YES",EarlyVerdict.WAIT)):
            self.assertIs(interruption_verdict(raw),result)


if __name__=="__main__":
    unittest.main()
