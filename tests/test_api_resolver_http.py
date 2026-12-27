"""Private resolver transport reuse without caching any authorization response."""
import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import unittest

import httpx

from omniduplex_native.api_asr import ApiASRError
from omniduplex_native.api_asr_routes import ASRResolver, PATH as ASR_PATH
from omniduplex_native.api_llm import ApiLLMError
from omniduplex_native.api_managed_routes import ManagedResolver, PATH as LLM_PATH
from omniduplex_native.api_tts import TTSError
from omniduplex_native.api_tts_routes import TTSResolver, PATH as TTS_PATH
from omniduplex_native.tts_route_parameters import TTS_COMPACT_HEADER, compact_voice_selection
from omniduplex_native import api_worker, api_asr_worker

TOKEN = "fixture_resolver_token_at_least_32_chars"
ASR = {"route":"oda_"+"a"*60, "connection_ref":"asr:model", "model_id":"fixture-asr"}
LLM = {"route":"odm_"+"b"*60, "connection_ref":"model:model", "model_id":"fixture-llm"}
TTS = {"route":"odt_"+"c"*60, "connection_ref":"tts:model", "model_id":"fixture-tts"}
ENV = {"OMNI_TTS_API_PROVIDER":"vllm", "OMNI_TTS_API_MODEL":"fixture-tts",
       "OMNI_TTS_API_VOICE":"default", "OMNI_TTS_API_BASE_URL":"http://fixture/v1",
       "OMNI_TTS_API_KEY":"fixture"}


class ResolverHttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_tts_compact_and_legacy_response_and_wrong_selection(self):
        replies = [
            {"env":ENV, "voice":"chosen-音色"},
            {"env":ENV, "voices":["default","chosen-音色"]},  # older Console
            {"env":ENV, "voice":"wrong"},
            {"env":ENV, "voices":["wrong"]},
            {"env":ENV, "voice":"default"},
            None,
        ]
        observed = []
        def lookup(req):
            self.assertEqual(json.loads(req.content), TTS)
            self.assertEqual(req.headers["Authorization"], "Bearer "+TOKEN)
            observed.append(compact_voice_selection(req.headers[TTS_COMPACT_HEADER]))
            config = replies[len(observed)-1]
            return httpx.Response(409) if config is None else httpx.Response(200, json={"descriptor":TTS,"config":config})
        resolver = TTSResolver("https://console.fixture"+TTS_PATH, TOKEN)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lookup)) as client:
            for _ in range(2):
                selected, env, voices = await resolver.select(TTS, client, compact=True, requested_voice="chosen-音色")
                self.assertEqual(selected[1], "default")  # original default baseline
                self.assertEqual(env, ENV)
                self.assertIn("chosen-音色", voices)
            for _ in range(2):
                with self.assertRaises(TTSError):
                    await resolver.select(TTS, client, compact=True, requested_voice="chosen-音色")
            _, _, voices = await resolver.select(TTS, client, compact=True)
            self.assertEqual(voices, ["default"])
            with self.assertRaises(TTSError):
                await resolver.select(TTS, client, compact=True)
        self.assertEqual(observed, ["chosen-音色"]*4 + [None,None])

    async def test_asr_and_llm_lifespan_never_cache_responses_or_cookies(self):
        for cls, route, path, error in ((ASRResolver, ASR, ASR_PATH, ApiASRError),
                                        (ManagedResolver, LLM, LLM_PATH, ApiLLMError)):
            calls = []
            def lookup(req):
                self.assertNotIn("cookie", req.headers)
                self.assertEqual(req.headers["authorization"], "Bearer "+TOKEN)
                self.assertEqual(json.loads(req.content), route)
                calls.append(req)
                if len(calls) == 3:
                    return httpx.Response(409)
                fields = {"provider":"vllm", "model":route["model_id"],
                          "base_url":"http://fixture/v1", "api_key":f"credential-{len(calls)}"}
                if cls is ManagedResolver:
                    fields["enable_thinking"] = None
                return httpx.Response(200, json={"descriptor":route, "config":fields},
                                      headers={"Set-Cookie":"tenant=private; Path=/"})
            resolver = cls("https://console.fixture"+path, TOKEN, transport=httpx.MockTransport(lookup))
            async with resolver.lifespan() as active:
                client = active.http_client
                self.assertIsNotNone(client)
                self.assertFalse(client.is_closed)
                self.assertEqual((await active.select(route)).api_key, "credential-1")
                self.assertEqual((await active.select(route)).api_key, "credential-2")
                with self.assertRaises(error):
                    await active.select(route)
                self.assertEqual(len(client.cookies), 0)
                self.assertIs(active.http_client, client)
            self.assertTrue(client.is_closed)
            self.assertIsNone(resolver.http_client)
            self.assertEqual(len(calls), 3)

    async def test_actual_worker_lifespan_binds_one_resolver_client(self):
        for module, cls, path, route in ((api_worker,ManagedResolver,LLM_PATH,LLM),
                                         (api_asr_worker,ASRResolver,ASR_PATH,ASR)):
            calls = []
            def lookup(req):
                calls.append(req)
                result = {"provider":"vllm","model":route["model_id"],
                          "base_url":"http://fixture/v1","api_key":"fixture"}
                if cls is ManagedResolver:
                    result["enable_thinking"] = None
                return httpx.Response(200, json={"descriptor":route,"config":result})
            resolver = cls("https://console.fixture"+path,TOKEN,transport=httpx.MockTransport(lookup))
            app = module.create_app(resolver)
            async with app.router.lifespan_context(app):
                active = app.state.resolver
                self.assertIsNotNone(active.http_client)
                self.assertIsNot(active,resolver)
                original = active.http_client
                for _ in range(2):
                    self.assertEqual((await active.select(route)).model,route["model_id"])
                self.assertIs(active.http_client, original)
            self.assertTrue(original.is_closed)
            self.assertEqual(len(calls),2)


    async def test_real_http_keepalive_reuses_transport_but_rechecks_each_post(self):
        # Local HTTP/1.1 fixture, not a third-party endpoint.
        arrivals = []
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def do_POST(self):
                descriptor = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                arrivals.append((self.path, self.client_address, descriptor, self.headers.get("Cookie")))
                config = {"provider":"vllm", "base_url":"http://fixture/v1",
                          "model":descriptor["model_id"], "api_key":"fixture"}
                if self.path == LLM_PATH:
                    config["enable_thinking"] = None
                body = json.dumps({"descriptor":descriptor,"config":config}).encode()
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(body)))
                self.send_header("Set-Cookie","tenant=fixture; Path=/")
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *_):
                pass
        server = ThreadingHTTPServer(("127.0.0.1",0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for cls, route, path in ((ASRResolver,ASR,ASR_PATH),(ManagedResolver,LLM,LLM_PATH)):
                resolver = cls(f"http://127.0.0.1:{server.server_port}"+path,TOKEN)
                async with resolver.lifespan() as active:
                    for _ in range(3):
                        self.assertEqual((await active.select(route)).model,route["model_id"])
                rows = [row for row in arrivals if row[0] == path]
                self.assertEqual(len(rows),3)
                self.assertEqual(len({row[1] for row in rows}),1)  # one TCP connection
                self.assertTrue(all(row[2] == route and row[3] is None for row in rows))
        finally:
            await asyncio.to_thread(server.shutdown)
            server.server_close()
            thread.join(timeout=3)
