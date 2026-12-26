"""Official Seed TTS 3.0 JSON protocol, mocked only."""
import asyncio
import base64
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from websockets.asyncio.server import serve
from websockets.asyncio.client import connect as real_connect
from omniduplex_native.api_tts import ADAPTERS, ResponseTTS, TTSError, settings_from_config

ENV = {"OMNI_TTS_API_PROVIDER": "volcengine_seed3",
       "OMNI_TTS_API_MODEL": "doubao-seed-tts-3.0", "OMNI_TTS_API_KEY": "fixture-api-key",
       "OMNI_TTS_API_VOICE": "S_test/with space", "OMNI_TTS_API_PARAMETERS": '{"rate":1.25,"pitch":2,"instructions":"fixture"}'}


class Seed3Test(unittest.IsolatedAsyncioTestCase):
    async def test_incremental_audio_before_close_and_no_cross_response_reuse(self):
        events = []
        first = asyncio.Event()
        async def server(ws):
            self.assertEqual(ws.request.path, "/api/v3/text-to-speech/S_test%2Fwith%20space/streaming-input")
            self.assertEqual(ws.request.headers["X-Api-Key"], "fixture-api-key")
            self.assertNotIn("X-Api-Resource-Id", ws.request.headers)
            init = json.loads(await ws.recv())
            self.assertEqual(init["model_id"], ENV["OMNI_TTS_API_MODEL"])
            self.assertEqual(init["output_format"], {"format":"pcm","sample_rate":24000})
            self.assertEqual(init["voice_settings"], {"speed":1.25,"volume":1.0,"pitch":2,"instructions":["fixture"]})
            await ws.send('{"event":"ready","session_id":"fixture"}')
            text = json.loads(await ws.recv())
            events.append(text)
            await ws.send(json.dumps({"event":"audio", "audio":base64.b64encode(b'\x01\x02').decode()}))
            events.append(json.loads(await ws.recv()))
            events.append(json.loads(await ws.recv()))
            await ws.send('{"event":"final","is_final":true,"reason":"TTS_STREAM_FINAL_REASON_CLOSED"}')
        async with serve(server, "127.0.0.1", 0) as service:
            port = service.sockets[0].getsockname()[1]
            profile, voice, language, instructions, *_ = settings_from_config(ENV)
            profile = replace(profile, endpoint=f"ws://127.0.0.1:{port}/api/v3/text-to-speech")
            pool = {}
            output = []
            async def audio(pcm):
                output.append(pcm)
                first.set()
            async def metric(*_, **__): pass
            for _ in range(2):
                first.clear()
                response = ResponseTTS(ADAPTERS[profile.name](profile, voice, language, instructions, pool, env=ENV))
                response.start(audio=audio, metric=metric)
                await response.append_text("第一句")
                await asyncio.wait_for(first.wait(), 2)
                await response.append_text("第二句")
                await response.send_eof()
                await response.worker
                self.assertFalse(pool)
                summary = response.primary.protocol
                self.assertEqual((summary["end_command"], summary["terminal"]), ("close", "closed"))
                self.assertEqual((summary["text_chunks"], summary["text_chars"]), (2, 6))
                self.assertLessEqual(summary["first_audio_ms"], summary["last_text_ms"])
            self.assertEqual(output,[b'\x01\x02']*2)
        self.assertEqual(events, [{"event":"text","content":"第一句"},{"event":"text","content":"第二句"},{"event":"close"}]*2)

    async def test_error_is_not_successful_completion(self):
        profile, voice, language, instructions, *_ = settings_from_config(ENV)
        adapter = ADAPTERS[profile.name](profile, voice, language, instructions, {}, env=ENV)
        from unittest.mock import AsyncMock
        adapter.recv = AsyncMock(return_value='{"event":"error","error":{"message":"secret"}}')
        adapter.ready = True
        adapter.final_requested = True
        with self.assertRaises(TTSError) as caught:
            await adapter.read_event()
        self.assertEqual(caught.exception.kind, "upstream_rejected")
        self.assertEqual(caught.exception.phase, "await_final")
        self.assertNotIn("secret", str(caught.exception))

    def test_legacy_auth_and_model_rejected(self):
        for changes in ({"OMNI_TTS_API_APP_ID":"old"}, {"OMNI_TTS_API_MODEL":"seed-icl-2.0"}):
            with self.assertRaises(ValueError):
                settings_from_config(dict(ENV, **changes))
