"""CPU-only tests for the independent ASR transport and official multipart API."""
import asyncio
import base64
import hashlib
import hmac
import io
import json
import struct
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from omniduplex_native.api_asr import (ASRConfig, ApiASRError, MAX_AUDIO_B64, MAX_RESPONSE,
                                        pcm_to_wav, transcribe)
from omniduplex_native.api_asr_routes import (ASR_FIELD, ASR_INFO, PATH, ASRResolver,
    asr_route_for_update, bound_route)
from omniduplex_native.api_asr_worker import (create_app, recognize, committed_transcript,
                                               recognize_until_disconnect)
from omniduplex_native.api_routes import DOMAIN
from starlette.requests import ClientDisconnect

KEY = "fixture-signing-key-of-at-least-32-bytes"
TOKEN = "fixture_asr_resolver_token_at_least_32_bytes"
SECRET = "fixture-asr-provider-secret"
ROUTE = {"route": "oda_" + "a"*60, "connection_ref": "asr:pm_one", "model_id": "test-asr"}
AUDIO = base64.b64encode(struct.pack("<5f", -2, -.5, 0, .5, 2)).decode()
PAYLOAD = {"audio": AUDIO, "format": "pcm_f32le", "sample_rate_hz": 16000}


def proof(route, *, exp=1060):
    data = json.dumps({**route, "exp": exp, "nonce": "0"*32}, separators=(",", ":")).encode()
    encoded = base64.urlsafe_b64encode(data).decode().rstrip("=")
    return "odr1_" + encoded + "." + hmac.new(KEY.encode(), DOMAIN + encoded.encode(), hashlib.sha256).hexdigest()


class AudioTests(unittest.TestCase):
    def test_pcm_is_exact_wav_and_invalid_input_is_rejected(self):
        with wave.open(io.BytesIO(pcm_to_wav(AUDIO)), "rb") as wav:
            self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()),
                             (1, 2, 16000, 5))
            self.assertEqual(struct.unpack("<5h", wav.readframes(5)), (-32767, -16384, 0, 16384, 32767))
        for audio in ("", "bad!", "AAAA", "x"*(MAX_AUDIO_B64+1),
                      base64.b64encode(struct.pack("<f", float("nan"))).decode(),
                      base64.b64encode(struct.pack("<f", float("inf"))).decode()):
            with self.assertRaises(ApiASRError):
                pcm_to_wav(audio)

    def test_signed_asr_is_immutable_and_cannot_reuse_llm_route(self):
        with patch("omniduplex_native.api_routes.time.time", return_value=1000), \
                patch("omniduplex_native.api_asr_routes.verify",
                      side_effect=lambda token, key, **kwargs: __import__("omniduplex_native.api_routes",
                          fromlist=["verify"]).verify(token, key, clock=lambda: 1000, **kwargs)):
            token = proof(ROUTE)
            runtime = asr_route_for_update({ASR_FIELD: token}, {}, KEY)
            self.assertEqual(json.loads(runtime[ASR_INFO]), ROUTE)
            self.assertEqual(bound_route(runtime), ROUTE["route"])
            self.assertEqual(asr_route_for_update({ASR_FIELD: token}, runtime, KEY), {})
            self.assertEqual(asr_route_for_update({}, runtime, KEY), {})
            for bad in (proof({**ROUTE, "route": "odm_"+"a"*60, "connection_ref":"model:pm_one"}),
                        proof({**ROUTE, "route": "oda_"+"b"*60}), proof(ROUTE, exp=999), token+"x"):
                with self.assertRaises(ValueError):
                    asr_route_for_update({ASR_FIELD: bad}, runtime, KEY)

    def test_official_roots_and_no_credentials_in_repr(self):
        for provider, root in (("deepseek", "https://api.deepseek.com"),
                ("siliconflow", "https://example.org/v1"), ("vllm", "http://metadata/v1"),
                ("xinference", "http://169.254.169.254/v1"), ("vllm", "http://x/v1?secret=x")):
            with self.assertRaises(ValueError):
                ASRConfig(provider, root, "asr", SECRET)
        self.assertNotIn(SECRET, repr(ASRConfig("siliconflow", "https://api.siliconflow.cn/v1", "asr", SECRET)))


class ASRTests(unittest.IsolatedAsyncioTestCase):
    async def test_official_multipart_and_no_credentials_in_errors(self):
        for provider, root, key in (("siliconflow", "https://api.siliconflow.cn/v1", SECRET),
                                      ("vllm", "http://router:8099/v1", ""),
                                      ("xinference", "http://router:9997/v1", SECRET)):
            def upstream(req):
                self.assertEqual(str(req.url), root+"/audio/transcriptions")
                self.assertEqual(req.method, "POST")
                self.assertEqual(req.headers.get("authorization"), "Bearer "+key if key else None)
                self.assertIn("multipart/form-data", req.headers["content-type"])
                self.assertIn(b'name="model"', req.content)
                self.assertIn(b"test-asr", req.content)
                self.assertIn(b'name="file"; filename="turn.wav"', req.content)
                self.assertIn(b"RIFF", req.content)
                return httpx.Response(200, json={"text":"  test transcript  "})
            config = ASRConfig(provider, root, "test-asr", key)
            self.assertEqual(await transcribe(config, pcm_to_wav(AUDIO),
                             transport=httpx.MockTransport(upstream)), "test transcript")
        config = ASRConfig("siliconflow", "https://api.siliconflow.cn/v1", "asr", SECRET)
        for result in (httpx.Response(302, headers={"Location":"https://evil.test"}),
                       httpx.Response(401, json={"message":SECRET}),
                       httpx.Response(200, json={"text":42}),
                       httpx.Response(200, content=b"x"*(MAX_RESPONSE+1))):
            with self.assertRaises(ApiASRError) as caught:
                await transcribe(config, pcm_to_wav(AUDIO), transport=httpx.MockTransport(lambda _:result))
            self.assertNotIn(SECRET, str(caught.exception))

    async def test_worker_resolves_every_turn_and_never_falls_back(self):
        lookups = []
        def lookup(req):
            self.assertEqual(req.url.path, PATH)
            self.assertEqual(req.headers["authorization"], "Bearer "+TOKEN)
            route = json.loads(req.content)
            lookups.append(route)
            if route != ROUTE:
                return httpx.Response(409)
            return httpx.Response(200, json={"descriptor":route, "config":{
                "provider":"siliconflow","base_url":"https://api.siliconflow.cn/v1",
                "model":"test-asr","api_key":SECRET}})
        resolver = ASRResolver("http://127.0.0.1:18145"+PATH, TOKEN, transport=httpx.MockTransport(lookup))
        async def provider(config, wav):
            self.assertEqual(config.api_key, SECRET)
            self.assertEqual(config.model, "test-asr")
            self.assertTrue(wav.startswith(b"RIFF"))
            return "recognized"
        app = create_app(resolver, provider)
        transport = httpx.ASGITransport(app=app)
        self.assertEqual(await recognize(ROUTE,AUDIO,transport=transport), "recognized")
        self.assertEqual(await recognize(ROUTE,AUDIO,transport=transport), "recognized")
        with self.assertRaises(ApiASRError):
            await recognize({**ROUTE,"route":"oda_"+"b"*60},AUDIO,transport=transport)
        self.assertEqual(lookups, [ROUTE, ROUTE, {**ROUTE,"route":"oda_"+"b"*60}])
        async with httpx.AsyncClient(transport=transport,base_url="http://worker") as client:
            for bad in ({"route":ROUTE,"audio":AUDIO,"api_key":SECRET},
                        {"route":{**ROUTE,"route":"odm_"+"a"*60},"audio":AUDIO},
                        {"route":ROUTE}, {"route":ROUTE,"audio":"invalid!"}):
                response = await client.post("/transcribe",json=bad)
                self.assertEqual(response.status_code, 400)
                self.assertNotIn(SECRET,response.text)

    async def test_resolver_rejects_cross_stage_response_and_untrusted_http(self):
        for url in ("http://remote"+PATH, "https://user:password@remote"+PATH, "https://remote/wrong"):
            with self.assertRaises(ValueError):
                ASRResolver(url, TOKEN)
        for result in (httpx.Response(409), httpx.Response(302,headers={"Location":"https://evil.test"}),
                httpx.Response(200,json={"descriptor":ROUTE,"config":{"provider":"vllm",
                    "base_url":"http://router/v1","model":"another","api_key":SECRET}}),
                httpx.Response(200,json={"descriptor":ROUTE,"config":{"provider":"vllm",
                    "base_url":"http://router/v1","model":"test-asr","api_key":SECRET,"enable_thinking":None}})):
            resolver = ASRResolver("https://console.internal"+PATH,TOKEN,
                                   transport=httpx.MockTransport(lambda _:result))
            with self.assertRaises(ApiASRError) as caught:
                await resolver.select(ROUTE)
            self.assertNotIn(SECRET,str(caught.exception))

    async def test_committed_audio_never_falls_back_on_failure(self):
        for result in ("", ApiASRError("upstream unavailable")):
            with patch("omniduplex_native.api_asr_worker.recognize",
                       new=AsyncMock(side_effect=result if isinstance(result, Exception) else None,
                                     return_value=result)) as call:
                with self.assertRaises(ApiASRError):
                    await committed_transcript(json.dumps(ROUTE),PAYLOAD)
                call.assert_awaited_once_with(ROUTE,AUDIO)
        with patch("omniduplex_native.api_asr_worker.recognize",new=AsyncMock(return_value="hello")) as call:
            self.assertEqual(await committed_transcript(json.dumps(ROUTE),PAYLOAD), "hello")
            with self.assertRaises(ApiASRError):
                await committed_transcript(json.dumps(ROUTE),{**PAYLOAD,"sample_rate_hz":8000})
            call.assert_awaited_once()

    async def test_disconnect_cancels_provider_work(self):
        started, cancelled = asyncio.Event(), asyncio.Event()
        async def provider(config, wav):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        async def receive():
            await started.wait()
            return {"type":"http.disconnect"}
        resolver = SimpleNamespace(select=AsyncMock(return_value=object()))
        request = SimpleNamespace(receive=receive)
        with self.assertRaises(ClientDisconnect):
            await asyncio.wait_for(recognize_until_disconnect(request,resolver,ROUTE,b"wav",provider),2)
        self.assertTrue(cancelled.is_set())

    async def test_cancelled_worker_request_releases_provider_task(self):
        started, released = asyncio.Event(), asyncio.Event()

        async def provider(config, wav):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                released.set()

        async def receive():
            await asyncio.Event().wait()

        resolver = SimpleNamespace(select=AsyncMock(return_value=object()))
        request = SimpleNamespace(receive=receive)
        task = asyncio.create_task(recognize_until_disconnect(request, resolver, ROUTE, b"wav", provider))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(released.is_set())
