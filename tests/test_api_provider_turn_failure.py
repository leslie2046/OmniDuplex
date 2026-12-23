"""Request isolation and safe provider diagnostics without a real provider."""
import asyncio
import unittest

import httpx

from omniduplex_native.api_llm import ApiLLMConfig, ApiLLMError, ApiLLMOutput, stream_chat
from omniduplex_native.api_stage_client import ApiStageClient
from omniduplex_native.api_tts_profile import SpeechUpdate
from omniduplex_native.api_tts_transport import PCMOutput, TTSStageTransport, TTSWorkerError
from omniduplex_native.provider_turn_failure import stage_failure, stage_marker


class ProviderRequestIsolation(unittest.IsolatedAsyncioTestCase):
    async def test_llm_and_tts_failures_are_terminal_for_only_one_request(self):
        for audio in (False, True):
            for partial in (False, True):
                with self.subTest(audio=audio, partial=partial):
                    gates = {rid:asyncio.Event() for rid in ("bad", "other", "next")}
                    closed = []
                    runs = []

                    async def stream(_, request, *args, **kwargs):
                        rid = args[0].text if audio else request[0]["content"]
                        runs.append(rid)
                        try:
                            await gates[rid].wait()
                            if rid == "bad":
                                if partial:
                                    yield PCMOutput(b"\x00\x00") if audio else ApiLLMOutput("partial")
                                raise TTSWorkerError("fake provider failure") if audio else ApiLLMError("fake provider failure")
                            yield PCMOutput(finish_reason="stop") if audio else ApiLLMOutput("good", finish_reason="stop")
                        finally:
                            closed.append(rid)

                    transport = TTSStageTransport(stream=stream) if audio else ApiStageClient(None, stream=stream)

                    async def submit(rid):
                        if audio:
                            await transport.add_request_async(rid, "same-session", SpeechUpdate(rid, rid, True))
                        else:
                            await transport.add_request_async(rid, [{"role":"user","content":rid}])

                    try:
                        await submit("bad")
                        await submit("other")
                        gates["bad"].set()
                        if partial:
                            chunk = await asyncio.wait_for(transport.get_output_async(), 1)
                            self.assertEqual(chunk.request_id, "bad")
                            self.assertIsNone(chunk.error)
                        failure = await asyncio.wait_for(transport.get_output_async(), 1)
                        self.assertEqual(failure.request_id, "bad")
                        self.assertTrue(failure.recoverable)
                        self.assertNotIn("bad", transport._active)
                        self.assertIn("other", transport._active)
                        self.assertIn("bad", closed)
                        await submit("next")
                        for rid in ("other", "next"):
                            gates[rid].set()
                            end = await asyncio.wait_for(transport.get_output_async(), 1)
                            self.assertEqual(end.request_id, rid)
                            self.assertIsNone(end.error)
                        self.assertCountEqual(runs, ["bad", "other", "next"])
                    finally:
                        await transport.aclose()

    def test_marker_does_not_trust_freeform_provider_messages(self):
        for stage in ("llm", "tts"):
            code = f"api_{stage}_turn_failed"
            self.assertEqual(stage_failure(stage_marker(stage)).code, code)
            self.assertIsNone(stage_failure(code))
            self.assertIsNone(stage_failure(stage_marker(stage) + " extra untrusted text"))
        self.assertIsNone(stage_failure("runtime_data_plane_stream_failed"))

    async def test_sse_frame_does_not_equal_first_visible_text(self):
        config = ApiLLMConfig("http://test.local/v1", "fictional")
        messages = [{"role":"user", "content":"synthetic-private-input"}]
        for content, expected in (
            (b"data: broken-private\n\n", ("sse_decode", 200, False, False, "none", "JSONDecodeError")),
            (b'data: {"usage":{"prompt_tokens":2}}\n\ndata: broken-private\n\n',
             ("sse_decode", 200, True, False, "none", "JSONDecodeError")),
            (b'data: {"choices":[{"delta":{"content":"hello-private"}}]}\n\ndata: broken-private\n\n',
             ("sse_decode", 200, True, True, "none", "JSONDecodeError")),
        ):
            with self.subTest(expected=expected):
                async with httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda req:httpx.Response(200, content=content))) as client:
                    with self.assertRaises(ApiLLMError) as error:
                        async for _ in stream_chat(config, messages, client=client):
                            pass
                    self.assertEqual(error.exception.diagnostics, expected)
                    self.assertNotIn("private", repr(error.exception.diagnostics))
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req:httpx.Response(429, content=b"private"))) as client:
            with self.assertRaises(ApiLLMError) as error:
                async for _ in stream_chat(config, messages, client=client):
                    pass
            self.assertEqual(error.exception.diagnostics[:5], ("http_status", 429, False, False, "none"))
