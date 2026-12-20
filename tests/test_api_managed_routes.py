import json
import os
import unittest
from unittest.mock import patch

import httpx

from omniduplex_native.api_llm import ApiLLMError, stream_chat
from omniduplex_native.api_managed_routes import ManagedResolver, PATH, resolver_from_env
from omniduplex_native.api_worker import create_app

TOKEN = "test_only_resolver_token_minimum_32_bytes"
ROUTE = {"route":"odm_"+"a"*60, "connection_ref":"model:pm_one", "model_id":"remote-model"}
MESSAGES = [{"role":"user", "content":"hello"}]


def response(descriptor=ROUTE, **overrides):
    return {"descriptor":descriptor, "config":{"provider":"deepseek","model":descriptor["model_id"],
        "base_url":"https://api.deepseek.com","api_key":"provider-secret","enable_thinking":False,**overrides}}


class ManagedTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_calls_selected_official_api_with_application_sampling(self):
        lookups = []
        def lookup(req):
            self.assertEqual(req.url.path, PATH)
            self.assertEqual(req.headers["authorization"], "Bearer "+TOKEN)
            descriptor = json.loads(req.content)
            lookups.append(descriptor)
            return httpx.Response(200, json=response(descriptor))

        resolver = ManagedResolver("https://console.internal"+PATH, TOKEN, transport=httpx.MockTransport(lookup))

        def upstream(req):
            self.assertEqual(str(req.url), "https://api.deepseek.com/chat/completions")
            self.assertEqual(req.headers["authorization"], "Bearer provider-secret")
            payload = json.loads(req.content)
            self.assertEqual(payload["model"], ROUTE["model_id"])
            self.assertEqual(payload["temperature"], .3)
            self.assertEqual(payload["max_tokens"], 32)
            self.assertEqual(payload["thinking"], {"type":"disabled"})
            return httpx.Response(200,text='data: {"choices":[{"delta":{"content":"Hello"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')

        async def provider(config, messages, **kwargs):
            self.assertNotIn("provider-secret", repr(config))
            async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
                async for item in stream_chat(config, messages, client=client, **kwargs):
                    yield item

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(resolver, provider)),
                                     base_url="http://worker") as client:
            payload = {"messages":MESSAGES,"tools":[],"sampling":{"temperature":.3,"max_tokens":32},"route":ROUTE}
            result = await client.post("/generate",json=payload)
            events = [json.loads(line) for line in result.text.splitlines()]
            self.assertEqual(events[-1]["finish_reason"],"stop")
            self.assertEqual("".join(e["text"] for e in events),"Hello")
            self.assertNotIn("provider-secret",result.text)
            self.assertNotIn(TOKEN,result.text)
            await client.post("/generate",json=payload)
            self.assertEqual(lookups,[ROUTE,ROUTE])
            rejected = await client.post("/generate",json={k:v for k,v in payload.items() if k!="route"})
            self.assertIn("Managed API route required", rejected.text)

    async def test_worker_rejects_revoked_and_legacy_routes(self):
        lookups = []

        def lookup(request):
            lookups.append(json.loads(request.content))
            return httpx.Response(409)

        async def provider(config, messages, **kwargs):
            self.fail("Rejected routes must never reach a provider")
            yield

        resolver = ManagedResolver("https://console.internal"+PATH,TOKEN,
                                    transport=httpx.MockTransport(lookup))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(resolver, provider)),
                                     base_url="http://worker") as client:
            payload = {"messages":MESSAGES,"tools":[],"sampling":{}}
            bad = await client.post("/generate",json={**payload,"route":ROUTE})
            self.assertIn("unavailable or stale", bad.text)
            legacy = await client.post("/generate",json={**payload,"route":{
                "route":"a","connection_ref":"local","model_id":"static"}})
            self.assertIn("Managed API route required", legacy.text)
        self.assertEqual(lookups, [ROUTE])

    def test_worker_requires_resolver_url_and_token(self):
        scheme = "https://console.internal" + PATH
        url, token = "OMNI_LLM_API_RESOLVE_URL", "OMNI_LLM_API_RESOLVE_TOKEN"
        for env in ({}, {url: scheme}, {token: TOKEN}):
            with patch.dict(os.environ, env, clear=True), self.assertRaises(ValueError):
                resolver_from_env({})
        with patch.dict(os.environ, {url: scheme, token: TOKEN}, clear=True):
            resolver = resolver_from_env({"timeout": 22, "include_usage": False})
        self.assertEqual(resolver.timeout, 22)
        self.assertFalse(resolver.include_usage)

    async def test_resolver_rejects_malformed_response_redirect_and_mismatch(self):
        for r in (httpx.Response(200,json=response(model="different")),
                  httpx.Response(200,json=response({**ROUTE,"route":"odm_"+"b"*60})),
                  httpx.Response(200,content="x"*20000),
                  httpx.Response(302,headers={"Location":"https://other.example"})):
            resolver = ManagedResolver("https://console.internal"+PATH,TOKEN,transport=httpx.MockTransport(lambda _:r))
            with self.assertRaises(ApiLLMError) as caught:
                await resolver.select(ROUTE)
            self.assertNotIn("provider-secret",str(caught.exception))
        for url in ("http://remote.internal"+PATH, "https://console.internal/wrong",
                    "https://user:secret@console.internal"+PATH, "https://console.internal"+PATH+"?secret=x"):
            with self.assertRaises(ValueError):
                ManagedResolver(url,TOKEN)
