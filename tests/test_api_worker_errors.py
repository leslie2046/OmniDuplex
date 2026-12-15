import unittest
from unittest.mock import patch

import httpx

from omniduplex_native.api_asr import ApiASRError
from omniduplex_native.api_asr_worker import recognize
from omniduplex_native.api_llm import ApiLLMError
from omniduplex_native.api_worker import WorkerEndpoint, stream_worker


class WorkerErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_asr_status_classification(self):
        route = {"route": "oda_" + "a" * 60,
                 "connection_ref": "asr:pm_one", "model_id": "test-asr"}
        for status, expected in (
            (400, "rejected invalid request"),
            (413, "request too large"),
            (502, "upstream recognition failed"),
            (503, "capacity exhausted"),
            (504, "timeout"),
            (500, "request failed"),
        ):
            with self.subTest(status=status):
                transport = httpx.MockTransport(
                    lambda _: httpx.Response(status, text="private upstream detail"))
                with self.assertRaisesRegex(ApiASRError, "^API ASR " + (
                    expected if status == 502 else "worker " + expected) + "$"):
                    await recognize(route, "AAAA", transport=transport)

    async def test_llm_status_classification(self):
        original = httpx.AsyncClient
        for status, expected in (
            (400, "rejected invalid request"),
            (413, "request too large"),
            (503, "capacity exhausted"),
            (500, "unavailable or stream interrupted"),
        ):
            with self.subTest(status=status):
                def client(**kwargs):
                    kwargs["transport"] = httpx.MockTransport(
                        lambda _: httpx.Response(status, text="private upstream detail"))
                    return original(**kwargs)
                with patch("omniduplex_native.api_worker.httpx.AsyncClient", client):
                    with self.assertRaisesRegex(ApiLLMError, "^API LLM worker " + expected + "$"):
                        _ = [o async for o in stream_worker(WorkerEndpoint("/unused", 1),
                             [{"role": "user", "content": "hello"}])]

    async def test_llm_and_asr_socket_timeouts(self):
        def timeout(request):
            raise httpx.ReadTimeout("private endpoint", request=request)
        route = {"route": "oda_" + "a" * 60,
                 "connection_ref": "asr:pm_one", "model_id": "test-asr"}
        with self.assertRaisesRegex(ApiASRError, "^API ASR worker timeout$"):
            await recognize(route, "AAAA", transport=httpx.MockTransport(timeout))
        original = httpx.AsyncClient
        def client(**kwargs):
            kwargs["transport"] = httpx.MockTransport(timeout)
            return original(**kwargs)
        with patch("omniduplex_native.api_worker.httpx.AsyncClient", client):
            with self.assertRaisesRegex(ApiLLMError, "^API LLM worker timeout$"):
                _ = [o async for o in stream_worker(WorkerEndpoint("/unused", 1),
                     [{"role": "user", "content": "hello"}])]
