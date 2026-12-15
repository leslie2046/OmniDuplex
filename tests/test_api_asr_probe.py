import asyncio
import base64
import hashlib
import hmac
import json
import struct
import time
import unittest
from unittest.mock import AsyncMock

import httpx
from starlette.applications import Starlette

from omniduplex_native.api_asr import ApiASRError
from omniduplex_native.api_asr_probe import PATH, PROOF_HEADER, SIGNATURE_HEADER, install, signature
from omniduplex_native.api_routes import DOMAIN

KEY = "fixture-api-asr-probe-signing-key-of-32-bytes"
ROUTE = {"route":"oda_"+"a"*60,"connection_ref":"asr:pm_demo","model_id":"asr-model"}
AUDIO = base64.b64encode(struct.pack("<h",1000)*4000).decode()
BODY = json.dumps({"audio_pcm16":AUDIO,"expected_text":"Hello, world!"}).encode()


def proof(route=ROUTE, *, nonce="a"*32, expiry=None):
    raw = json.dumps({**route,"exp":int(time.time())+60 if expiry is None else expiry,"nonce":nonce}).encode()
    encoded = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return "odr1_"+encoded+"."+hmac.new(KEY.encode(),DOMAIN+encoded.encode(),hashlib.sha256).hexdigest()


def headers(token, body=BODY):
    return {PROOF_HEADER:token,SIGNATURE_HEADER:signature(KEY,token,body)}


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_signed_transcription_only_probe_is_bounded_and_single_use(self):
        provider = AsyncMock(return_value="Ｈｅｌｌｏ world。")
        app = Starlette()
        install(app,key=KEY,transcribe=provider)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://head") as client:
            token = proof()
            self.assertEqual((await client.post(PATH,content=BODY)).status_code,401)
            self.assertEqual((await client.post(PATH,content=BODY+b" ",headers=headers(token))).status_code,401)
            self.assertEqual((await client.post(PATH,content=BODY,headers={**headers(token),"Origin":"https://browser"})).status_code,401)
            llm = proof({"route":"odm_"+"a"*60,"connection_ref":"model:pm_demo","model_id":"asr-model"})
            self.assertEqual((await client.post(PATH,content=BODY,headers=headers(llm))).status_code,401)
            expired = proof(expiry=int(time.time())-5)
            self.assertEqual((await client.post(PATH,content=BODY,headers=headers(expired))).status_code,401)
            provider.assert_not_awaited()
            response = await client.post(PATH,content=BODY,headers=headers(token))
            self.assertEqual(response.status_code,200)
            self.assertEqual(set(response.json()),{"code","total_ms"})
            self.assertEqual(response.json()["code"],"ok")
            self.assertEqual(response.headers["cache-control"],"no-store")
            descriptor, pcm = provider.call_args.args
            self.assertEqual(descriptor,ROUTE)
            self.assertEqual(len(base64.b64decode(pcm)),16000)
            self.assertNotIn("Hello",response.text)
            self.assertEqual((await client.post(PATH,content=BODY,headers=headers(token))).status_code,409)
            provider.assert_awaited_once()
            for nonce, text, expected in (("b"*32,"wrong","asr_mismatch"),("c"*32,"","asr_empty"),
                                           ("d"*32,ApiASRError("private upstream"),"asr_failed")):
                provider.return_value=text
                provider.side_effect=text if isinstance(text,Exception) else None
                result=await client.post(PATH,content=BODY,headers=headers(proof(nonce=nonce)))
                self.assertEqual(result.json()["code"],expected)
                self.assertNotIn("private",result.text)
            invalid=json.dumps({"audio_pcm16":"AAAA","expected_text":"Hello"}).encode()
            token=proof(nonce="e"*32)
            self.assertEqual((await client.post(PATH,content=invalid,headers=headers(token,invalid))).status_code,400)
            self.assertEqual(provider.await_count,4)
