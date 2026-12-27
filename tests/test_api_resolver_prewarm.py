import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import unittest
import httpx
from starlette.applications import Starlette
from starlette.routing import Route
from omniduplex_native.api_resolver_prewarm import WarmupEndpoint, route_input, schedule, close
from omniduplex_native.api_resolver_cache import ResolverCache, PROOF_HEADER, VALIDATED_HEADER
from omniduplex_native.api_routes import ROUTE_INFO, route_descriptor
from omniduplex_native.api_asr_routes import ASR_INFO
from omniduplex_native.api_tts_routes import TTS_INFO, TTS_PARAMETERS
from omniduplex_native.api_managed_routes import ManagedResolver, PATH
from test_api_resolver_http import ASR, LLM, TTS, TOKEN
from test_api_resolver_cache import PROOF


class PrewarmTests(unittest.IsolatedAsyncioTestCase):
    async def test_warm_config_no_provider_and_each_task_rechecks(self):
        calls = []
        async def authority(req):
            proof = req.headers.get(PROOF_HEADER)
            calls.append(proof)
            if len(calls) == 3:
                return httpx.Response(409)
            if proof:
                return httpx.Response(204, headers={VALIDATED_HEADER: "1"})
            return httpx.Response(200, headers={PROOF_HEADER: PROOF}, json={
                "descriptor": LLM, "config": {"base_url": "https://fixture.invalid/v1", "api_key": "synthetic",
                    "model": LLM["model_id"], "provider": "vllm", "enable_thinking": None}})
        cache = ResolverCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(authority)) as rpc:
            resolver = ManagedResolver("https://console.fixture"+PATH, TOKEN, http_client=rpc, cache=cache)
            warm = WarmupEndpoint(lambda _app: cache, lambda _app, route, _, temporary: replace(resolver, cache=temporary).select(route),
                                  route_input(route_descriptor))
            app = Starlette(routes=[Route("/resolver/prewarm", warm.endpoint, methods=["POST"])])
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://worker") as head:
                payload = {"route": LLM}
                self.assertEqual((await head.post("/resolver/prewarm",json=payload)).status_code,204)
                self.assertEqual((await head.post("/resolver/prewarm",json=payload)).status_code,204)
                self.assertEqual(calls,[None])
                self.assertEqual((await resolver.select(LLM)).api_key,"synthetic")
                from omniduplex_native.api_llm import ApiLLMError
                with self.assertRaises(ApiLLMError):
                    await resolver.select(LLM)
                self.assertEqual(calls,[None,PROOF,PROOF])

    async def test_verified_runtime_background_bounded_and_cancelled(self):
        started = asyncio.Event()
        calls = []
        async def warm(kind, payload):
            calls.append((kind, payload))
            if len(calls) == 3:
                started.set()
            await asyncio.Future()
        session = SimpleNamespace(session_id="fixture-session", runtime_config={
            ROUTE_INFO:json.dumps(LLM), ASR_INFO:json.dumps(ASR), TTS_INFO:TTS,
            TTS_PARAMETERS:{"voice":"default"}})
        with patch("omniduplex_native.api_resolver_prewarm._warm", side_effect=warm):
            schedule(session)
            schedule(session)
            await asyncio.wait_for(started.wait(), 1)
            self.assertEqual({kind for kind,_ in calls},{"asr","llm","tts"})
            self.assertEqual(len(calls),3)
            await close(session)
            from omniduplex_native.api_resolver_prewarm import _sessions,_tasks
            self.assertNotIn(session.session_id,_sessions)
            self.assertEqual(len(_tasks),0)

    async def test_no_warmup_ttl_disabled_or_while_existing_fill(self):
        disabled = ResolverCache(ttl=0)
        self.assertFalse(disabled.needs_warmup(LLM))
        cache = ResolverCache(ttl=600)
        self.assertTrue(cache.needs_warmup(LLM))
        ticket = await cache.acquire(LLM)
        self.assertFalse(cache.needs_warmup(LLM))
        ticket.release()
        self.assertTrue(cache.needs_warmup(LLM))

    async def test_slow_or_failed_speculation_never_fences_foreground(self):
        cache = ResolverCache(ttl=600)
        reservation = cache.reserve_warmup(LLM)
        self.assertIsNotNone(reservation)
        self.assertFalse(cache.needs_warmup(LLM))
        real = await asyncio.wait_for(cache.acquire(LLM),.1)
        self.assertTrue(real.leader)
        # A failed speculative task must not remove the real slot.
        cache.finish_warmup(reservation,None)
        real.commit(b"real",{"api_key":"new"},PROOF,["600"])
        real.release()
        self.assertEqual(cache.begin(LLM).entry.body,b"real")
        # A racing success cannot publish after foreground invalidated/rotated.
        cache.invalidate_route(LLM["route"])
        reservation = cache.reserve_warmup(LLM)
        temporary = ResolverCache(ttl=600)
        old = await temporary.acquire(LLM)
        old.commit(b"old",{"api_key":"old"},PROOF,["600"])
        old.release()
        cache.invalidate_route(LLM["route"])
        cache.finish_warmup(reservation,temporary.peek_warmed(LLM))
        self.assertIsNone(cache.begin(LLM).entry)

    async def test_seed3_preconnect_only_for_authorized_audio_session(self):
        from omniduplex_native.api_resolver_prewarm import _preconnect_state,_preconnect_tasks
        route={**TTS,"model_id":"doubao-seed-tts-3.0"}
        session=SimpleNamespace(session_id="seed3-ready", config=SimpleNamespace(resolved_modalities=["audio"]),
            runtime_config={TTS_INFO:route,TTS_PARAMETERS:{"voice":"default"}})
        actions=[]
        async def request(payload,path="/session/preconnect"):
            actions.append((path,payload))
        with patch.dict("os.environ",{"OMNI_TTS_SEED3_PRECONNECT":"1"}),patch(
                "omniduplex_native.api_resolver_prewarm._preconnect",side_effect=request),patch(
                "omniduplex_native.api_resolver_prewarm._warm",new_callable=AsyncMock) as lookup:
            schedule(session);schedule(session)
            await asyncio.sleep(0)
            self.assertEqual(actions,[("/session/preconnect",{"session":"seed3-ready","route":route,
                                                             "parameters":{"voice":"default"}})])
            lookup.assert_not_awaited()
            session.config.resolved_modalities=["text"]
            schedule(session)
            await asyncio.sleep(0)
            self.assertEqual(actions[-1],("/session/preconnect/cancel",{"session":"seed3-ready"}))
            await close(session)
            self.assertNotIn(session.session_id,_preconnect_state)

    async def test_selected_non_seed3_and_global_disable(self):
        route={**TTS,"model_id":"custom-provider-model"}
        session=SimpleNamespace(session_id="other-tts",config=SimpleNamespace(resolved_modalities=["audio"]),
            runtime_config={TTS_INFO:route,TTS_PARAMETERS:{}})
        with patch.dict("os.environ",{"OMNI_TTS_PRECONNECT":"1","OMNI_TTS_SEED3_PRECONNECT":"0"}),patch(
                "omniduplex_native.api_resolver_prewarm._preconnect",new_callable=AsyncMock) as request,patch(
                "omniduplex_native.api_resolver_prewarm._warm",new_callable=AsyncMock) as lookup:
            schedule(session);schedule(session)
            await asyncio.sleep(0)
            request.assert_awaited_once_with({"session":"other-tts","route":route,"parameters":{}})
            lookup.assert_not_awaited()
            await close(session)
        with patch.dict("os.environ",{"OMNI_TTS_PRECONNECT":"0"}),patch(
                "omniduplex_native.api_resolver_prewarm._preconnect",new_callable=AsyncMock) as request,patch(
                "omniduplex_native.api_resolver_prewarm._warm",new_callable=AsyncMock) as lookup:
            schedule(session)
            await asyncio.sleep(0)
            request.assert_not_awaited()
            lookup.assert_awaited_once_with("tts",{"route":route,"voice":None})
            await close(session)
