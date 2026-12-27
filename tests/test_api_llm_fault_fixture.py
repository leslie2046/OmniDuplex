"""Actual HTTP LLM adapter + StageClient, entirely ephemeral loopback."""

import asyncio
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx

from omniduplex_native.api_llm import ApiLLMConfig
from omniduplex_native.api_stage_client import ApiStageClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from realtime_fault_provider_fixture import (
    CANCEL_PROMPT, FAULT_PROMPT, FOLLOWUP_PREFIX, MAX_REQUESTS, MODEL, PARTIAL,
    PEER_CODE, PEER_PREFIX, PROVIDER_PRIVATE, MALFORMED_PRIVATE, FaultProviderFixture,
)


CODE = "OD0123456789ABCDEF"


class LocalFaultFixtureTest(unittest.IsolatedAsyncioTestCase):
    async def test_http503_and_malformed_sse_recover_with_peer(self):
        for partial in (False, True):
            with self.subTest(partial=partial):
                async with FaultProviderFixture(partial=partial, synchronize_peer=True) as fixture:
                    config = ApiLLMConfig(fixture.base_url, MODEL, timeout=5)
                    stage = ApiStageClient(config)
                    try:
                        await stage.add_request_async("bad", [{"role": "user", "content": FAULT_PROMPT}])
                        await stage.add_request_async("peer", [{"role": "user", "content": PEER_PREFIX + PEER_CODE}])
                        seen = {"bad": [], "peer": [], "recovered": []}
                        done = set()
                        async with asyncio.timeout(7):
                            while len(done) < 3:
                                event = await stage.get_output_async()
                                seen[event.request_id].append(event)
                                if event.error or event.output.finish_reason:
                                    self.assertNotIn(event.request_id, done)
                                    done.add(event.request_id)
                                    if event.request_id == "bad":
                                        self.assertTrue(event.recoverable)
                                        self.assertNotIn(PROVIDER_PRIVATE, event.error)
                                        self.assertNotIn(MALFORMED_PRIVATE, event.error)
                                        self.assertEqual([e.output.text for e in seen["bad"][:-1]],
                                                         [PARTIAL] if partial else [])
                                        fixture.failure_seen.set()
                                        await stage.add_request_async("recovered", [
                                            {"role": "user", "content": FOLLOWUP_PREFIX + CODE}])
                                    else:
                                        self.assertIsNone(event.error)
                                        self.assertEqual(event.output.finish_reason, "stop")
                        self.assertEqual(seen["peer"][-1].output.text, PEER_CODE)
                        self.assertEqual(seen["recovered"][-1].output.text, CODE)
                        self.assertEqual(fixture.counts, {"fault": 1, "peer": 1, "recovery": 1})
                        self.assertEqual(fixture.requests, 3)
                        self.assertEqual(fixture.rejected, 0)
                        self.assertFalse(stage._active)
                    finally:
                        await stage.aclose()

    async def test_cancel_fences_old_stream_and_new_request_succeeds(self):
        async with FaultProviderFixture() as fixture:
            # The actual stream_chat owns its client and ignores proxy variables.
            proxies = {key: "http://127.0.0.1:1" for key in (
                "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")}
            with patch.dict(os.environ, proxies, clear=True):
                stage = ApiStageClient(ApiLLMConfig(fixture.base_url, MODEL, timeout=5))
                try:
                    await stage.add_request_async("old", [{"role": "user", "content": CANCEL_PROMPT}])
                    async with asyncio.timeout(3):
                        await fixture.cancel_started.wait()
                        while not stage.outputs_queue.qsize():
                            await asyncio.sleep(.01)
                    # Intentionally leave old output queued when cancelling.
                    await stage.abort_requests_async(["old"])
                    await asyncio.wait_for(fixture.cancelled.wait(), 2)
                    await stage.add_request_async("new", [{"role": "user", "content": FOLLOWUP_PREFIX + CODE}])
                    async with asyncio.timeout(3):
                        while True:
                            event = await stage.get_output_async()
                            self.assertEqual(event.request_id, "new")
                            self.assertIsNone(event.error)
                            self.assertEqual(event.output.text, CODE)
                            if event.output.finish_reason:
                                self.assertEqual(event.output.finish_reason, "stop")
                                break
                    self.assertEqual(fixture.counts, {"cancel": 1, "recovery": 1})
                    self.assertFalse(stage._active)
                    self.assertEqual(fixture.requests, 2)
                finally:
                    await stage.aclose()

    async def test_reject_credentials_unknown_prompt_and_budget(self):
        async with FaultProviderFixture() as fixture:
            async with httpx.AsyncClient(trust_env=False, timeout=2) as http:
                endpoint = fixture.base_url + "/chat/completions"
                valid = {"model": MODEL, "stream": True,
                         "messages": [{"role": "user", "content": FOLLOWUP_PREFIX + CODE}]}
                reject = await http.post(endpoint, headers={"Authorization": "Bearer synthetic-not-real"},
                                         json=valid)
                self.assertEqual(reject.status_code, 403)
                reject = await http.post(endpoint, json={**valid, "messages": [{"role": "user", "content": "unknown"}]})
                self.assertEqual(reject.status_code, 400)
                reject = await http.post(endpoint, json={**valid, "max_tokens": 65})
                self.assertEqual(reject.status_code, 400)
                reject = await http.post(endpoint, content=b"x" * 2049,
                                         headers={"Content-Type": "application/json"})
                self.assertEqual(reject.status_code, 413)
                for _ in range(MAX_REQUESTS - 4):
                    self.assertEqual((await http.post(endpoint, json=valid)).status_code, 200)
                self.assertEqual((await http.post(endpoint, json=valid)).status_code, 429)
                self.assertEqual(fixture.counts, {"recovery": MAX_REQUESTS - 4})
                self.assertEqual(fixture.rejected, 5)
