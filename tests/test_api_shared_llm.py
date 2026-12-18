"""CPU regression tests for the shared native LLM slot."""
import asyncio
import json
from pathlib import Path
import yaml
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from omniduplex_native.api_profile import REQUEST_KEY, prepare_profile, use_api
from omniduplex_native.api_routes import ROUTE_INFO
from omniduplex_native.shared_llm import SharedClient, SharedProcessor, remote


def request(rid, api=False):
    entries = {}
    if api:
        route = {"route": "managed", "connection_ref": "one", "model_id": "qwen"}
        entries[ROUTE_INFO] = NS(scalar_data=json.dumps(route))
        entries[REQUEST_KEY] = NS(scalar_data=json.dumps({"route": route}))
    return NS(request_id=rid, additional_information=NS(entries=entries))


class Endpoint:
    def __init__(self):
        self.queue = asyncio.Queue()
        self.get_output_async = self.queue.get
        self.add_request_async = AsyncMock()
        self.abort_requests_async = AsyncMock()
        self.shutdown = Mock()

    def emit(self, rid, value):
        self.queue.put_nowait(NS(outputs=[NS(request_id=rid, finish_reason="stop", value=value)]))


class SharedTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.local, self.api = Endpoint(), Endpoint()
        self.client = SharedClient(self.local, self.api)
        self.addCleanup(self.client.shutdown)

    def test_readonly_stage_defaults(self):
        source = Path(__file__).resolve().parents[1] / "deploy/native/cascade_judge_9b.yaml"
        argv = ["serve", "--deploy-config", str(source)]
        with patch.dict("os.environ", {
                "OD_ASR_DEFAULTS": '{"temperature":0.1,"max_tokens":123}',
                "OD_JUDGE_DEFAULTS": '{"temperature":0,"max_tokens":2}',
                "OMNIDUPLEX_SHARED_LLM": "0"}):
            with prepare_profile(yaml.safe_load(source.read_text()), argv):
                stages = yaml.safe_load(Path(argv[2]).read_text())["stages"]
                self.assertEqual(stages[0]["default_sampling_params"]["max_tokens"], 123)
                self.assertEqual(stages[1]["default_sampling_params"]["max_tokens"], 2)
                self.assertEqual(stages[2]["default_sampling_params"]["max_tokens"], 1024)

    def test_profile(self):
        with patch.dict("os.environ", {"OMNIDUPLEX_SHARED_LLM": "1", "OMNI_LLM_API_ROUTE_SECRET": ""}):
            with self.assertRaises(ValueError):
                prepare_profile({"pipeline": "omniduplex_cascade_judged"}, ["--stage-id", "none"])
            self.assertFalse(use_api({}))
            self.assertTrue(use_api({ROUTE_INFO: "{}"}))

    def test_partial_route_rejected(self):
        for key in (REQUEST_KEY, ROUTE_INFO):
            req = request("one", True)
            del req.additional_information.entries[key]
            with self.assertRaises(ValueError):
                remote(req)

    async def test_mixed_and_poll_timeout(self):
        local, api = request("a"), request("b", True)
        for req in (local, api):
            await self.client.add_request_async(req)
        self.api.add_request_async.assert_awaited_once_with(api)
        self.local.add_request_async.assert_awaited_once_with(local)
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(self.client.get_output_async(), .01)
        self.api.emit("b", "remote")
        self.local.emit("a", "gpu")
        results = [await asyncio.wait_for(self.client.get_output_async(), 1) for _ in range(2)]
        self.assertEqual({b.outputs[0].value for b in results}, {"remote", "gpu"})

    async def test_abort_after_prefetch(self):
        req = request("b", True)
        await self.client.add_request_async(req)
        self.api.emit("b", "stale")
        self.local.emit("a", "gpu")
        self.assertEqual((await self.client.get_output_async()).outputs[0].value, "gpu")
        await self.client.abort_requests_async(["b"])
        self.local.abort_requests_async.assert_not_called()
        self.api.abort_requests_async.assert_awaited_once_with(["b"])
        await self.client.add_request_async(req)
        self.api.emit("b", "fresh")
        result = await asyncio.wait_for(self.client.get_output_async(), 1)
        self.assertEqual(result.outputs[0].value, "fresh")
        self.client.shutdown()
        self.client.shutdown()
        self.api.shutdown.assert_called_once()
        self.local.shutdown.assert_called_once()

    def test_processor(self):
        local, api = Mock(request_states={}), Mock(request_states={})
        proc = SharedProcessor(local, api)
        a, b = request("a"), request("b", True)
        proc.add_request(a)
        proc.add_request(b)
        local.add_request.assert_called_once_with(a)
        api.add_request.assert_called_once_with(b)
        api.request_states["b"] = NS(external_req_id="external")
        api.abort_requests_collecting_outputs.return_value = (["b"], [])
        self.assertEqual(proc.abort_requests(["external"], internal=False), ["b"])
        local.abort_requests_collecting_outputs.assert_not_called()
        proc.process_outputs([NS(api_event=True)])
        api.process_outputs.assert_called_once()
        local.process_outputs.assert_not_called()

    async def test_mixed_abort_does_not_serialize_transports(self):
        await self.client.add_request_async(request("a", True))
        await self.client.add_request_async(request("b"))
        notified = asyncio.Event()

        async def stalled(ids):
            await notified.wait()
            raise RuntimeError("remote drain failed")

        self.api.abort_requests_async.side_effect = stalled
        self.local.abort_requests_async.side_effect = lambda ids: notified.set()
        with self.assertRaisesRegex(RuntimeError, "remote drain failed"):
            await asyncio.wait_for(self.client.abort_requests_async(["a", "b"]), 1)
        self.local.abort_requests_async.assert_awaited_once_with(["b"])
        self.api.abort_requests_async.assert_awaited_once_with(["a"])

    async def test_late_add_failure_preserves_reused_id(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed(req):
            entered.set()
            await release.wait()
            raise RuntimeError("old request")

        self.api.add_request_async.side_effect = delayed
        old = asyncio.create_task(self.client.add_request_async(request("a", True)))
        await asyncio.wait_for(entered.wait(), 1)
        await self.client.abort_requests_async(["a"])
        self.api.add_request_async.side_effect = None
        await self.client.add_request_async(request("a", True))
        release.set()
        with self.assertRaisesRegex(RuntimeError, "old request"):
            await old
        self.api.emit("a", "new")
        output = await asyncio.wait_for(self.client.get_output_async(), 1)
        self.assertEqual(output.outputs[0].value, "new")
