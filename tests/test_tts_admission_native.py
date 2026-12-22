"""Admission regression against the actual plugin in the Native image."""
import asyncio
import base64
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from omniduplex_native.cascade import CascadeDuplexPlugin


class TTSNativeAdmission(unittest.TestCase):
    def test_tts_settings_open_without_exposing_private_runtime_configuration(self):
        import hashlib
        import hmac
        import time
        from vllm_omni.engine.duplex.plugin import DuplexRuntimeConfigError
        from omniduplex_native.api_routes import DOMAIN
        from omniduplex_native.api_tts_routes import TTS_FIELD, TTS_INFO, TTS_PARAMETERS
        from omniduplex_native.tts_route_parameters import TTS_PARAMETER_DIGEST, TTS_WIRE_PARAMETERS, parameter_digest

        plugin = CascadeDuplexPlugin(lambda *_: None)
        plugin.api_tts_stage = 5
        key = "fixture-only-TTS-route-signing-key"
        options = {"voice": "fixture-speaker", "rate": 50}
        route = {"route": "odt_" + "a" * 60, "connection_ref": "tts:fixture", "model_id": "x5_clone"}
        claims = {**route, TTS_PARAMETER_DIGEST: parameter_digest(options), "exp": int(time.time()) + 60,
                  "nonce": "a" * 32}
        encoded = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        signature = hmac.new(key.encode(), DOMAIN + encoded.encode(), hashlib.sha256).hexdigest()
        extra = {TTS_FIELD: f"odr1_{encoded}.{signature}", TTS_WIRE_PARAMETERS: options}

        async def open_config(fields):
            config = SimpleNamespace(extra_body=fields, instructions=None, voice=None)
            # The framework performs this validation before prepare_runtime_config.
            plugin.validate_client_extra_body(config.extra_body)
            return await plugin.prepare_runtime_config(config, model_config=None)

        with patch.dict(os.environ, OMNI_LLM_API_ROUTE_SECRET=key):
            # Reproduce the observed admission failure from the legacy wire shape.
            with self.assertRaisesRegex(DuplexRuntimeConfigError, "server-owned: tts_parameters"):
                asyncio.run(open_config({TTS_FIELD: extra[TTS_FIELD], TTS_PARAMETERS: options}))
            runtime = asyncio.run(open_config(extra))
            self.assertEqual(runtime[TTS_INFO], route)
            self.assertEqual(runtime[TTS_PARAMETERS], options)
            with self.assertRaises(DuplexRuntimeConfigError):
                asyncio.run(open_config({TTS_WIRE_PARAMETERS: options}))
            plugin.api_tts_stage = None
            with self.assertRaisesRegex(DuplexRuntimeConfigError, "API TTS is unavailable"):
                asyncio.run(open_config(extra))
            local = asyncio.run(open_config({"tts_speaker": "Vivian"}))
            self.assertNotIn(TTS_INFO, local)
            self.assertNotIn(TTS_PARAMETERS, local)
            self.assertEqual(local["tts_speaker"], "Vivian")
