"""Private ASR/LLM wire contracts do not propagate external OTLP trace headers."""
from contextlib import aclosing
from dataclasses import asdict
import asyncio
import base64
import json
import os
import struct
import unittest
from unittest.mock import patch

import httpx
from omniduplex_native.api_asr_worker import recognize
from omniduplex_native.api_llm import ApiLLMOutput
from omniduplex_native.api_worker import WorkerEndpoint, stream_worker

ASR_ROUTE = {"route":"oda_"+"a"*60,"connection_ref":"asr:pm_one","model_id":"asr"}
LLM_ROUTE = {"route":"odm_"+"a"*60,"connection_ref":"model:pm_one","model_id":"llm"}
LEGACY = {"OMNI_OTEL_ENABLED":"1", "OMNI_OTEL_SAMPLE_RATIO":"invalid-unused-value",
          "OMNI_OTEL_INCLUDE_REQUEST_ID":"1", "OTEL_EXPORTER_OTLP_HEADERS":"Authorization=private"}
FORBIDDEN = {"traceparent","tracestate","baggage","authorization"}


class RPCWithoutOTLP(unittest.IsolatedAsyncioTestCase):
    async def test_asr_success_has_no_trace_headers(self):
        payload = base64.b64encode(struct.pack("<f", 0)).decode()
        def receive(request):
            self.assertTrue(FORBIDDEN.isdisjoint(k.lower() for k in request.headers))
            self.assertEqual(json.loads(request.content), {"route":ASR_ROUTE,"audio":payload})
            return httpx.Response(200,json={"text":"ok"})
        with patch.dict(os.environ,LEGACY):
            self.assertEqual(await recognize(ASR_ROUTE,payload,transport=httpx.MockTransport(receive)),"ok")

    async def test_llm_success_has_no_trace_headers(self):
        records=[ApiLLMOutput("ok"), ApiLLMOutput("",finish_reason="stop")]
        def receive(request):
            self.assertTrue(FORBIDDEN.isdisjoint(k.lower() for k in request.headers))
            self.assertEqual(json.loads(request.content)["route"],LLM_ROUTE)
            return httpx.Response(200,text="\n".join(json.dumps(asdict(x)) for x in records))
        original=httpx.AsyncClient
        def client(**kwargs):
            kwargs["transport"]=httpx.MockTransport(receive)
            return original(**kwargs)
        with patch.dict(os.environ,LEGACY), patch("omniduplex_native.api_worker.httpx.AsyncClient",client):
            result=[o async for o in stream_worker(WorkerEndpoint("/unused",1),
                        [{"role":"user","content":"fixture"}],route=LLM_ROUTE)]
        self.assertEqual(result[-1].finish_reason,"stop")

    async def test_llm_early_close_releases_private_stream(self):
        released=asyncio.Event()
        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield (json.dumps(asdict(ApiLLMOutput("ok")))+"\n").encode()
                await asyncio.Event().wait()
            async def aclose(self):
                released.set()
        original=httpx.AsyncClient
        def client(**kwargs):
            kwargs["transport"]=httpx.MockTransport(lambda request:httpx.Response(200,stream=Stream()))
            return original(**kwargs)
        with patch.dict(os.environ,LEGACY), patch("omniduplex_native.api_worker.httpx.AsyncClient",client):
            async with aclosing(stream_worker(WorkerEndpoint("/unused",1),
                           [{"role":"user","content":"fixture"}],route=LLM_ROUTE)) as stream:
                self.assertEqual((await anext(stream)).text,"ok")
        self.assertTrue(released.is_set())
