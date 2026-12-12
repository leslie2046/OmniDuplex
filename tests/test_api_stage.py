import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from omniduplex_native.api_stage import ApiStageClient, ApiOutputProcessor
from omniduplex_native.remote_llm import ApiConfig, StreamEvent, PAYLOAD_KEY
from omniduplex_native.stage_timing import llm_token_counts


def client():
    fields = dict(stage_id=2, stage_type="llm", model_stage="llm", is_comprehension=True,
                  requires_multimodal_data=False, engine_input_source=[1], final_output=True,
                  final_output_type="text", default_sampling_params=None, prompt_transform_func=None,
                  prompt_expand_func=None, custom_process_input_func=None)
    plan = SimpleNamespace(metadata=SimpleNamespace(**fields), replica_id=0, num_replicas=1,
                           stage_vllm_config=None)
    return ApiStageClient(plan, ApiConfig("http://example.test/v1", "test"))


def request(rid="r"):
    return SimpleNamespace(request_id=rid, external_req_id=rid,
                           model_intermediate_buffer={PAYLOAD_KEY: '{"messages":[]}'}, sampling_params=None)


class ApiStageTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_output_and_usage(self):
        c = client()
        p = ApiOutputProcessor(c)
        r = request()
        async def fake(*args):
            yield StreamEvent("hello")
            yield StreamEvent("hello world", "stop", [], {"prompt_tokens": 8, "completion_tokens": 2})
        with patch("omniduplex_native.api_stage.stream_chat", fake):
            p.add_request(r, None)
            await c.add_request_async(r)
            a = p.process_outputs((await c.get_output_async()).outputs).request_outputs[0]
            b = p.process_outputs((await c.get_output_async()).outputs).request_outputs[0]
        self.assertEqual(a.outputs[0].text, "hello")
        self.assertFalse(a.finished)
        self.assertEqual(llm_token_counts(a), (None, None))
        self.assertTrue(b.finished)
        self.assertEqual(b.outputs[0].text, "hello world")
        self.assertEqual(b.outputs[0].token_ids, [])
        self.assertEqual(llm_token_counts(b), (8, 2))
        self.assertEqual(p.pop_native_text_metrics("r"), {"num_generation_tokens": 2})
        self.assertFalse(p.request_states)
        self.assertFalse(c.generations)
        c.shutdown()

    async def test_abort_drops_queued_output(self):
        c = client()
        p = ApiOutputProcessor(c)
        r = request()
        started = asyncio.Event()
        stopped = asyncio.Event()
        async def fake(*args):
            try:
                yield StreamEvent("first")
                yield StreamEvent("first stale")
                started.set()
                await asyncio.Event().wait()
            finally:
                stopped.set()
        with patch("omniduplex_native.api_stage.stream_chat", fake):
            p.add_request(r, None)
            await c.add_request_async(r)
            p.process_outputs((await c.get_output_async()).outputs)
            await asyncio.wait_for(started.wait(), 1)
            ids, outputs = p.abort_requests_collecting_outputs(["r"], internal=False, commit_state=False)
            self.assertEqual(outputs[0].outputs[0].text, "first")
            await c.abort_requests_async(ids)
            p.commit_aborted_request_state(["r"], internal=False)
            self.assertTrue(stopped.is_set())
            self.assertFalse(c.generations)
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(c.get_output_async(), 0.05)
        c.shutdown()
