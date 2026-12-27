"""Worker cache must only release credentials after fresh validation."""
import asyncio
import json
import os
from pathlib import Path
import unittest
import yaml
from unittest.mock import patch

import httpx

from omniduplex_native.api_resolver_cache import (ResolverCache, cache_lifespan, CACHE_HEADER, PROOF_HEADER,
                                                   VALIDATED_HEADER)
from omniduplex_native.api_resolver_cache_policy import (TTL_ENV, TTL_HEADER, parse_cache_ttl)
from omniduplex_native.api_asr_routes import ASRResolver, PATH as ASR_PATH
from omniduplex_native.api_asr import ApiASRError
from omniduplex_native.api_managed_routes import ManagedResolver, PATH as LLM_PATH
from omniduplex_native.api_llm import ApiLLMError
from omniduplex_native.api_tts_routes import TTSResolver, PATH as TTS_PATH
from omniduplex_native.api_tts import TTSError, TTSTiming
from test_api_resolver_http import ASR, LLM, TTS, ENV, TOKEN

PROOF = "fixture."+"a"*64


class CacheStateTests(unittest.TestCase):
    def test_absolute_ttl_eviction_and_route_generation_fence(self):
        clock=[0.]
        cache=ResolverCache(ttl=600,limit=2,now=lambda:clock[0])
        first=cache.begin(LLM)
        late=cache.begin(LLM)
        first.commit(b"fixture",{"api_key":"synthetic"},PROOF,["600"])
        hit=cache.begin(LLM)
        self.assertEqual(hit.headers()[PROOF_HEADER],PROOF)
        self.assertEqual(hit.entry.expires,600)
        clock[0]=599.9
        response=httpx.Response(204,headers={VALIDATED_HEADER:"1"})
        self.assertEqual(hit.hit(response,b""),b"fixture")
        self.assertEqual(hit.entry.expires,600)
        # Reject concurrent disagreement and prevent any old result refill.
        with self.assertRaises(ValueError):
            late.commit(b"old",{"api_key":"different"},PROOF,["600"])
        with self.assertRaises(ValueError):
            hit.hit(response,b"")
        new=cache.begin(LLM)
        self.assertNotIn(PROOF_HEADER,new.headers())
        new.commit(b"new",{"api_key":"new"},PROOF,["600"])
        with self.assertRaises(ValueError):
            first.commit(b"fixture",{"api_key":"synthetic"},PROOF)
        first.invalidate()
        self.assertEqual(cache.begin(LLM).entry.body,b"new")
        clock[0]=1200
        cache.sweep()
        self.assertFalse(cache.slots)
        with self.assertRaises(ValueError):
            new.commit(b"stale",{"api_key":"new"},PROOF)
        for route in (ASR,LLM,TTS):
            cache.begin(route)
        self.assertEqual(len(cache.slots),2)

    def test_configurable_ttl_and_authority_bound(self):
        self.assertEqual(parse_cache_ttl(None),600)
        for raw in ("0","1","120","600","3600"):
            self.assertEqual(parse_cache_ttl(raw),int(raw))
        for raw in ("","-1","0.5","3601","99999","inf"," 600","６００"):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError,TTL_ENV):
                parse_cache_ttl(raw)
        for local, authoritative, expected in ((600,["120"],120),(120,["600"],120),
                                                (600,[],60),(600,["600"],600)):
            clock=[0.]
            cache=ResolverCache(ttl=local,now=lambda:clock[0])
            first=cache.begin(LLM)
            clock[0]=1.0  # response latency cannot extend server TTL
            first.commit(b"fixture",{"api_key":"synthetic"},PROOF,authoritative)
            self.assertEqual(cache.begin(LLM).entry.expires,expected)
            clock[0]=expected-.01
            self.assertIsNotNone(cache.begin(LLM).entry)
            clock[0]=expected
            self.assertIsNone(cache.begin(LLM).entry)
        with patch.dict(os.environ,{},clear=True):
            self.assertEqual(ResolverCache().ttl,600)
        with patch.dict(os.environ,{TTL_ENV:"42"}):
            self.assertEqual(ResolverCache().ttl,42)
        for malformed in (["0"],["bad"],["600","600"],["3601"]):
            cache=ResolverCache(ttl=600)
            ticket=cache.begin(LLM)
            ticket.commit(b"fixture",{"api_key":"synthetic"},PROOF,malformed)
            self.assertIsNone(cache.begin(LLM).entry)

    def test_compose_ttl_only_applies_to_console_and_three_workers(self):
        root = Path(__file__).resolve().parents[1]
        for file, targets in (("docker-compose.console.yml", {"api"}),
                              ("docker-compose.stages.yml", {"asr-api","llm-api","tts-api"})):
            services=yaml.safe_load((root/file).read_text())["services"]
            actual={name for name, spec in services.items() if TTL_ENV in (spec.get("environment") or {})}
            self.assertEqual(actual, targets)
            for name in targets:
                self.assertEqual(services[name]["environment"][TTL_ENV], "${OMNI_API_RESOLVER_CACHE_TTL_S-600}")

    def test_exact_route_options_and_selected_voice_isolation(self):
        cache=ResolverCache()
        for variant in ("voice-a","voice-b"):
            slot=cache.begin(TTS,variant)
            self.assertNotIn(PROOF_HEADER,slot.headers())
            slot.commit(variant.encode(),{"voice":variant},PROOF)
        self.assertEqual(cache.begin(TTS,"voice-a").entry.body,b"voice-a")
        self.assertIsNone(cache.begin({**TTS,"route":"odt_"+"f"*60},"voice-a").entry)
        cache.invalidate_route(TTS["route"])
        self.assertIsNone(cache.begin(TTS,"voice-a").entry)
        self.assertIsNone(cache.begin(TTS,"voice-b").entry)


class CacheTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_lifespan_optional_config_and_disable(self):
        for raw, expected in (("0",None),("123",123)):
            with patch.dict(os.environ,{TTL_ENV:raw}):
                async with cache_lifespan() as cache:
                    self.assertEqual(cache.ttl if cache is not None else None,expected)
        with patch.dict(os.environ,{TTL_ENV:"-1"}):
            with self.assertRaisesRegex(ValueError,TTL_ENV):
                async with cache_lifespan():
                    self.fail("invalid environment value accepted")

    async def test_short_ttl_does_not_abort_an_authorized_cold_fill(self):
        clock=[0.]
        cache=ResolverCache(ttl=1,now=lambda:clock[0])
        ticket=await cache.acquire(LLM)
        try:
            clock[0]=1.1
            cache.sweep()
            ticket.commit(b"fixture",{"api_key":"synthetic"},PROOF,["1"])
            self.assertIsNone(cache.begin(LLM).entry)
        finally:
            ticket.release()

    async def test_all_three_authoritatively_recheck_every_task_and_never_use_rejected_cache(self):
        for kind, route, path, cls, error in (("asr", ASR, ASR_PATH, ASRResolver, ApiASRError),
                                             ("llm", LLM, LLM_PATH, ManagedResolver, ApiLLMError),
                                             ("tts", TTS, TTS_PATH, TTSResolver, TTSError)):
            calls=[]
            config=({"env":ENV,"voice":"default"} if kind=="tts" else
                    {"provider":"vllm","model":route["model_id"],"base_url":"http://fixture/v1","api_key":"fixture"})
            if kind=="llm": config["enable_thinking"]=None
            def lookup(req):
                self.assertEqual(json.loads(req.content),route)
                self.assertEqual(req.headers[CACHE_HEADER],"1")
                calls.append(req.headers.get(PROOF_HEADER))
                if len(calls)==2:
                    return httpx.Response(204,headers={VALIDATED_HEADER:"1","X-OD-Resolver-Handler-Ms":"1"})
                if len(calls)==3:
                    return httpx.Response(409)
                if len(calls)==5:
                    # Do not mistake a bare 204 for a valid authority response.
                    return httpx.Response(204)
                return httpx.Response(200,headers={PROOF_HEADER:PROOF},json={
                    "descriptor":route,"config":config,**({"timings":{"resolver_lookup_ms":55}} if kind=="tts" else {})})
            cache=ResolverCache()
            async with httpx.AsyncClient(transport=httpx.MockTransport(lookup)) as http:
                if kind=="tts":
                    resolver=cls("https://console.fixture"+path,TOKEN)
                    async def select(timing=None):
                        return await resolver.select(route,http,compact=True,cache=cache,timing=timing)
                else:
                    resolver=cls("https://console.fixture"+path,TOKEN,http_client=http,cache=cache)
                    async def select(timing=None):
                        return await resolver.select(route)
                first=TTSTiming()
                await select(first)
                hit=TTSTiming()
                await select(hit)
                if kind=="tts":
                    self.assertGreater(first.points["resolver_body_bytes"],0)
                    self.assertEqual(hit.points["resolver_body_bytes"],0)
                    self.assertIsNone(hit.points["resolver_lookup_ms"])  # not replayed
                with self.assertRaises(error):
                    await select()
                await select()
                with self.assertRaises(error):
                    await select()
                await select()
                self.assertEqual(calls,[None,PROOF,PROOF,None,PROOF,None])

    async def test_concurrent_cold_fill_and_each_waiter_validates(self):
        cache=ResolverCache()
        waiting=asyncio.Event()
        release=asyncio.Event()
        calls=[]
        async def lookup(req):
            proof=req.headers.get(PROOF_HEADER)
            calls.append(proof)
            if proof is None:
                waiting.set()
                await release.wait()
                return httpx.Response(200,headers={PROOF_HEADER:PROOF},json={"descriptor":LLM,"config":{
                    "provider":"vllm","model":LLM["model_id"],"base_url":"http://fixture/v1",
                    "api_key":"fixture","enable_thinking":None}})
            return httpx.Response(204,headers={VALIDATED_HEADER:"1"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(lookup)) as http:
            resolver=ManagedResolver("https://console.fixture"+LLM_PATH,TOKEN,http_client=http,cache=cache)
            tasks=[asyncio.create_task(resolver.select(LLM)) for _ in range(5)]
            await waiting.wait()
            await asyncio.sleep(0)
            self.assertEqual(calls,[None])
            release.set()
            results=await asyncio.gather(*tasks)
            self.assertEqual(len(results),5)
            self.assertEqual(calls,[None]+[PROOF]*4)

    async def test_concurrent_invalidation_discards_late_validated_response(self):
        cache=ResolverCache()
        waiting=asyncio.Event()
        release=asyncio.Event()
        calls=0
        async def lookup(req):
            nonlocal calls
            calls+=1
            if calls==1:
                return httpx.Response(200,headers={PROOF_HEADER:PROOF},json={"descriptor":LLM,"config":{
                    "provider":"vllm","model":LLM["model_id"],"base_url":"http://fixture/v1",
                    "api_key":"fixture","enable_thinking":None}})
            if calls==2:
                waiting.set()
                await release.wait()
                return httpx.Response(204,headers={VALIDATED_HEADER:"1"})
            return httpx.Response(409)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lookup)) as http:
            resolver=ManagedResolver("https://console.fixture"+LLM_PATH,TOKEN,http_client=http,cache=cache)
            await resolver.select(LLM)
            old=asyncio.create_task(resolver.select(LLM))
            await waiting.wait()
            try:
                with self.assertRaises(ApiLLMError):
                    await resolver.select(LLM)
            finally:
                release.set()
            with self.assertRaises(ApiLLMError):
                await old
            self.assertIsNone(cache.begin(LLM).entry)

    async def test_legacy_console_concurrent_full_success_and_no_cached_proof(self):
        cache=ResolverCache()
        async def lookup(req):
            self.assertNotIn(PROOF_HEADER,req.headers)
            await asyncio.sleep(0)
            return httpx.Response(200,json={"descriptor":LLM,"config":{
                "provider":"vllm","model":LLM["model_id"],"base_url":"http://fixture/v1",
                "api_key":"fixture","enable_thinking":None}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(lookup)) as http:
            resolver=ManagedResolver("https://console.fixture"+LLM_PATH,TOKEN,http_client=http,cache=cache)
            results=await asyncio.gather(*(resolver.select(LLM) for _ in range(5)))
            self.assertEqual(len(results),5)
            self.assertIsNone(cache.begin(LLM).entry)

    async def test_network_failure_removes_old_config_and_no_fallback(self):
        cache=ResolverCache()
        calls=[]
        def lookup(req):
            calls.append(req.headers.get(PROOF_HEADER))
            if len(calls)==2:
                raise httpx.ReadTimeout("synthetic")
            return httpx.Response(200,headers={PROOF_HEADER:PROOF},json={"descriptor":ASR,"config":{
                "provider":"vllm","model":ASR["model_id"],"base_url":"http://fixture/v1","api_key":"fixture"}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(lookup)) as http:
            resolver=ASRResolver("https://console.fixture"+ASR_PATH,TOKEN,http_client=http,cache=cache)
            await resolver.select(ASR)
            with self.assertRaises(ApiASRError):
                await resolver.select(ASR)
            await resolver.select(ASR)
        self.assertEqual(calls,[None,PROOF,None])
