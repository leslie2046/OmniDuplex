import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import unittest
from unittest.mock import patch

from omniduplex_native.api_capacity import Admission, capacity_from_env, validate_capacity
from omniduplex_native.api_asr_worker import create_app as asr_app
from omniduplex_native.api_worker import create_app as llm_app


class CapacityTests(unittest.TestCase):
    def test_defaults_and_independent_overrides(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(capacity_from_env("OMNI_ASR_API_MAX_CONCURRENT"), 4)
            self.assertEqual(capacity_from_env("OMNI_LLM_API_MAX_CONCURRENT"), 4)
        with patch.dict(os.environ, {"OMNI_ASR_API_MAX_CONCURRENT": "8",
                                     "OMNI_LLM_API_MAX_CONCURRENT": "16"}):
            self.assertEqual(capacity_from_env("OMNI_ASR_API_MAX_CONCURRENT"), 8)
            self.assertEqual(capacity_from_env("OMNI_LLM_API_MAX_CONCURRENT"), 16)

    def test_invalid_values_fail_closed(self):
        for value in ("", "0", "-1", "129", "1.5", "abc", " 4", "999999999"):
            with self.subTest(value=value), patch.dict(os.environ, {"LIMIT": value}):
                with self.assertRaises(ValueError):
                    capacity_from_env("LIMIT")
        for value in (True, 0, 129, 1.5, "4"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate_capacity(value)
                with self.assertRaises(ValueError):
                    asr_app(None, max_concurrent=value)
                with self.assertRaises(ValueError):
                    llm_app(None, max_concurrent=value)

    def test_valid_boundaries(self):
        for value in (1, 4, 128):
            self.assertEqual(validate_capacity(value), value)
            self.assertIsNotNone(asr_app(None, max_concurrent=value))
            self.assertIsNotNone(llm_app(None, max_concurrent=value))


    def test_accounting(self):
        admission = Admission(1)
        self.assertTrue(admission.try_acquire())
        self.assertFalse(admission.try_acquire())
        self.assertEqual(admission.snapshot(), {
            "limit": 1, "active": 1, "available": 0,
            "accepted": 1, "rejected": 1, "released": 0, "saturated": True})
        admission.release()
        self.assertEqual(admission.snapshot()["available"], 1)
        self.assertEqual(admission.snapshot()["released"], 1)
        with self.assertRaises(RuntimeError):
            admission.release()


class WorkerStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_asr_capacity_status_and_recovery(self):
        import base64
        import struct
        ROUTE = {"route": "oda_" + "a" * 60, "connection_ref": "asr:pm_one", "model_id": "test-asr"}
        AUDIO = base64.b64encode(struct.pack("<f", 0.0)).decode()
        started, release = asyncio.Event(), asyncio.Event()

        async def transcribe(config, wav):
            started.set()
            await release.wait()
            return "private transcript"

        app = asr_app(SimpleNamespace(select=AsyncMock(return_value=object())),
                      transcribe, max_concurrent=1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://worker") as client:
            spec = {"route": ROUTE, "audio": AUDIO}
            first = asyncio.create_task(client.post("/transcribe", json=spec))
            try:
                await asyncio.wait_for(started.wait(), 2)
                self.assertEqual((await client.post("/transcribe", json=spec)).status_code, 503)
                status = await client.get("/status")
                self.assertEqual(status.headers["cache-control"], "no-store")
                self.assertEqual(status.json(), {
                    "limit": 1, "active": 1, "available": 0,
                    "accepted": 1, "rejected": 1, "released": 0, "saturated": True})
                self.assertEqual((await client.get("/health")).status_code, 204)
            finally:
                release.set()
                await asyncio.wait_for(first, 2)
            self.assertEqual((await client.get("/status")).json()["released"], 1)
            self.assertEqual((await client.get("/status")).json()["active"], 0)

    async def test_llm_status_does_not_expose_request_data(self):
        from omniduplex_native.api_llm import ApiLLMOutput
        route = {"route": "odm_" + "a" * 60, "connection_ref": "model:pm_one", "model_id": "llm"}
        started, release = asyncio.Event(), asyncio.Event()

        async def stream(config, messages, **kwargs):
            started.set()
            await release.wait()
            yield ApiLLMOutput("private result", finish_reason="stop")

        resolver = SimpleNamespace(select=AsyncMock(return_value=object()))
        app = llm_app(resolver, stream, max_concurrent=1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://worker") as client:
            spec = {"messages": [{"role": "user", "content": "private prompt"}],
                    "tools": [], "sampling": None, "route": route}
            first = asyncio.create_task(client.post("/generate", json=spec))
            try:
                await asyncio.wait_for(started.wait(), 2)
                self.assertEqual((await client.post("/generate", json=spec)).status_code, 503)
                status = await client.get("/status")
                self.assertEqual(status.json()["active"], 1)
                self.assertEqual(status.json()["rejected"], 1)
                self.assertNotIn("private", status.text)
            finally:
                release.set()
                await asyncio.wait_for(first, 2)
            self.assertEqual((await client.get("/status")).json()["active"], 0)
            self.assertEqual((await client.post("/generate", json={})).status_code, 400)
            status = (await client.get("/status")).json()
            self.assertEqual(status["accepted"], 2)
            self.assertEqual(status["released"], 2)
