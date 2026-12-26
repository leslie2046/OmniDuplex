"""Provider instrumentation through parsed HTTP/WS paths, no provider credentials or calls."""
import asyncio
import base64
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from omniduplex_native import otel_logs
from omniduplex_native.api_llm import ApiLLMConfig, stream_chat
from omniduplex_native.api_worker import create_app
from omniduplex_native.api_tts import ADAPTERS, settings_from_config
from omniduplex_native.api_tts_connections import SessionConnections
import test_api_asr
from test_api_tts_connections import Socket, env_for, run_response
from test_volcengine_realtime_asr import _test_realtime_stream_sends_before_commit_and_flushes_short_tail


class ProviderTelemetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = []
        def capture(component, event, **fields):
            self.events.append((component, event, fields))
        # Actual SDK export/redaction is separately tested. Here inspect exactly
        # what the provider adapter passes to the SDK before serialization.
        self.hook = patch.object(otel_logs, "emit_detail", side_effect=capture, create=True)
        self.hook.start()
        self.addCleanup(self.hook.stop)

    def values(self, component, event):
        return [fields for c, e, fields in self.events if c == component and e == event]

    async def test_llm_http_mock_visible_partial_final_and_error(self):
        replies = [
            {"choices": [{"delta": {"reasoning_content": "private-thinking", "content": "Hello"}}]},
            {"choices": [{"delta": {"content": " world private-provider-key"}, "finish_reason": "stop"}]},
        ]
        async def resolved(_):
            return ApiLLMConfig("http://model.invalid/v1", "mock-model", "private-provider-key")
        async def provider(config, messages, *, tools, sampling):
            def upstream(request):
                self.assertIn(b"private-system", request.content)
                return httpx.Response(200, text="".join("data: " + json.dumps(e) + "\n\n" for e in replies) + "data: [DONE]\n\n")
            async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
                async for output in stream_chat(config, messages, tools=tools, sampling=sampling, client=client):
                    yield output
        transport = httpx.ASGITransport(app=create_app(SimpleNamespace(select=resolved), provider))
        async with httpx.AsyncClient(transport=transport, base_url="http://worker") as client:
            payload = {"route": {"route": "odm_"+"a"*60}, "messages": [{"role":"system","content":"private-system"}], "tools":[]}
            self.assertEqual((await client.post("/generate", json=payload)).status_code, 200)
            replies[:] = [{"error": {"code":"rate_limit_exceeded","message":"Provider overloaded: private-provider-key"}}]
            self.assertIn("error", (await client.post("/generate", json=payload)).text)
        results = self.values("llm", "provider.result")
        self.assertEqual([(x["result_kind"], x["text"]) for x in results], [("partial","Hello"),("final","Hello world [redacted]")])
        self.assertEqual([x["outcome"] for x in self.values("llm","provider.request.finished")], ["success","failed"])
        self.assertEqual(self.values("llm","provider.error")[0]["error_code"], "rate_limit_exceeded")
        self.assertEqual(self.values("llm","provider.error")[0]["message"], "Provider overloaded: [redacted]")
        self.assertEqual(len({x["request_ref"] for x in self.values("llm","provider.request.started")}), 2)
        self.assertFalse(any("provider.connection" in e for _,e,_ in self.events))
        for forbidden in ("private-thinking","private-system","private-provider-key","private-error-body"):
            self.assertNotIn(forbidden, str(self.events))

    async def test_asr_http_worker_two_turns(self):
        await test_api_asr.ASRTests("test_worker_resolves_every_turn_and_never_falls_back").test_worker_resolves_every_turn_and_never_falls_back()
        self.assertEqual([x["text"] for x in self.values("asr","provider.result")], ["recognized","recognized"])
        self.assertEqual(len({x["request_ref"] for x in self.values("asr","provider.request.started")}), 2)
        self.assertFalse(any("provider.connection" in e for _,e,_ in self.events))

    async def test_asr_realtime_actual_cumulative_transcript(self):
        await _test_realtime_stream_sends_before_commit_and_flushes_short_tail()
        self.assertEqual(self.values("asr","provider.connection.opened")[0]["transport"], "websocket")
        results = self.values("asr","provider.result")
        self.assertEqual(results[0]["text"], "天汽")
        self.assertEqual(results[-1]["text"], "天气南京")
        self.assertEqual(results[-1]["result_kind"], "final")
        self.assertEqual(len(self.values("asr","provider.connection.closed")),1)
        self.assertNotIn("mock-key",str(self.events))
        def check_no_blob():
            for _,_,fields in self.events:
                self.assertFalse(any(isinstance(x,bytes) for x in fields.values()))
                self.assertNotIn("audio",fields)
        check_no_blob()

    async def test_tts_actual_reuse_and_audio_sizes_no_raw_audio(self):
        provider = "volcengine_seed3"
        env = env_for(provider)
        profile,voice,language,instruct,*_ = settings_from_config(env)
        pool = SessionConnections()
        ws = Socket(provider)
        for _ in range(2):
            lease = pool.begin("private-session")
            await pool.take(lease,provider,b"fixture")
            adapter = ADAPTERS[provider](profile,voice,language,instruct,lease.pool,env=env,
                                         managed=True,reuse_meta=lease.meta)
            with patch("omniduplex_native.api_tts.connect", AsyncMock(return_value=ws)):
                await run_response(adapter)
            await pool.finish(lease,True)
        await pool.close_session("private-session")
        self.assertEqual(len(self.values("tts","provider.connection.opened")),1)
        self.assertEqual(len(self.values("tts","provider.connection.reused")),1)
        self.assertEqual(len(self.values("tts","provider.connection.closed")),1)
        self.assertEqual([x["result_kind"] for x in self.values("tts","provider.result")],
                         ["audio_first","audio_final","audio_first","audio_final"])
        for fields in self.values("tts","provider.result"):
            self.assertEqual(fields["audio_bytes"],2)
            self.assertNotIn("text",fields)
        self.assertNotIn(base64.b64encode(b"\x01\x02").decode(),str(self.events))
        self.assertNotIn("private-session",str(self.events))
        self.assertNotIn("mock-key",str(self.events))

    async def test_tts_failed_turn_preserves_real_status_and_no_payload(self):
        env = env_for("vllm")
        profile,voice,language,instruct,*_ = settings_from_config(env)
        ws = Socket("vllm", error_after_audio=True)
        adapter = ADAPTERS["vllm"](profile,voice,language,instruct,{},env=env,managed=True)
        from omniduplex_native.api_tts import TTSError
        with patch("omniduplex_native.api_tts.connect", AsyncMock(return_value=ws)):
            with self.assertRaises(TTSError):
                await run_response(adapter)
        self.assertEqual(self.values("tts","provider.request.finished")[0]["outcome"], "failed")
        self.assertEqual(len(self.values("tts","provider.error")),1)
        self.assertEqual(self.values("tts","provider.error")[0]["message"],"fixture failure")
        self.assertEqual(len(self.values("tts","provider.connection.closed")),1)

    async def test_seed3_error_while_flush_send_is_pending(self):
        from omniduplex_native.api_tts import Seed3Failure

        class PendingFlush(Socket):
            async def send(self, raw):
                if json.loads(raw).get("event") == "flush":
                    self.emit(event="error", error={"code": "internal_error"})
                    await asyncio.Future()  # Cancelled when the receiver sees the error.
                await super().send(raw)

        provider = "volcengine_seed3"
        env = env_for(provider)
        profile, voice, language, instruct, *_ = settings_from_config(env)
        adapter = ADAPTERS[provider](profile, voice, language, instruct, {}, env=env, managed=True)
        with patch("omniduplex_native.api_tts.connect", AsyncMock(return_value=PendingFlush(provider))):
            with self.assertRaises(Seed3Failure):
                await asyncio.wait_for(run_response(adapter), 2)
        summary = self.values("tts", "provider.request.finished")[0]["protocol"]
        self.assertEqual(summary["terminal"], "error")
        self.assertEqual(summary["end_state_at_terminal"], "sending")
        self.assertIn("end_start_ms", summary)
        self.assertNotIn("end_sent_ms", summary)

    async def test_seed3_actual_support_request_id_and_connection_reuse_error(self):
        class FailingSecond(Socket):
            def __init__(self):
                super().__init__("volcengine_seed3")
                self.batch = 0
            async def send(self, raw):
                data = json.loads(raw)
                if data.get("event") == "text":
                    self.batch += 1
                if self.batch == 2 and data.get("event") == "flush":
                    self.messages.append(data)
                    self.emit(event="error", error={"type":"internal_error", "code":"internal_error",
                              "message":"Synthesis overloaded mock-key", "request_id":"12345678-1234-1234-1234-123456789abc"})
                    return
                await super().send(raw)
        provider = "volcengine_seed3"
        env = env_for(provider)
        profile,voice,language,instruct,*_ = settings_from_config(env)
        pool = SessionConnections()
        socket = FailingSecond()
        from omniduplex_native.api_tts import TTSError
        with patch("omniduplex_native.api_tts.connect", AsyncMock(return_value=socket)) as connect:
            for index in range(2):
                lease = pool.begin("private-session")
                await pool.take(lease,provider,b"fixture")
                adapter = ADAPTERS[provider](profile,voice,language,instruct,lease.pool,env=env,
                                             managed=True,reuse_meta=lease.meta)
                if index == 0:
                    await run_response(adapter)
                else:
                    with self.assertRaises(TTSError):
                        await run_response(adapter)
                await pool.finish(lease,index == 0)
            self.assertEqual(connect.await_count,1)
            actual = connect.await_args.kwargs["additional_headers"]["X-Request-Id"]
        self.assertEqual(self.values("tts","provider.connection.opened")[0]["connection_id"],actual)
        self.assertEqual(self.values("tts","provider.connection.reused")[0]["connection_id"],actual)
        self.assertEqual(self.values("tts","provider.connection.closed")[0]["connection_id"],actual)
        error = self.values("tts","provider.error")[0]
        summaries = self.values("tts", "provider.request.finished")
        self.assertEqual([x["protocol"]["terminal"] for x in summaries], ["flushed", "error"])
        self.assertEqual(summaries[1]["request_ref"], error["request_ref"])
        for item in summaries:
            summary = item["protocol"]
            self.assertEqual(summary["end_command"], "flush")
            self.assertEqual(summary["end_state_at_terminal"], "sent")
            self.assertEqual((summary["text_chunks"], summary["text_chars"], summary["audio_bytes"]), (1, 2, 2))
            self.assertLessEqual(summary["last_text_ms"], summary["end_start_ms"])
            self.assertLessEqual(summary["end_sent_ms"], summary["terminal_ms"])
            self.assertNotIn("测试", str(summary))
        self.assertEqual(error["connection_id"],actual)
        self.assertEqual(error["provider_request_id"],"12345678-1234-1234-1234-123456789abc")
        self.assertEqual(error["message"],"Synthesis overloaded [redacted]")
        self.assertEqual(error["error_type"],"internal_error")
        self.assertEqual(error["error_code"],"internal_error")
        self.assertEqual(len({x["request_ref"] for x in self.values("tts","provider.request.started")}),2)
        self.assertEqual(socket.close_count,1)
        self.assertFalse(pool.idle)
        self.assertNotIn("mock-key",str(self.events))

if __name__ == "__main__":
    unittest.main()
