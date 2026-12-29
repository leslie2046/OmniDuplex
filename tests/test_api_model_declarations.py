import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
import yaml

from omniduplex_native.asr_model_profiles import (
    admitted_model, asr_presets, local_asr_supported, local_asr_values,
    load_stream_models, model_root, reserved_streaming_id, streaming_model,
    validated_parameters,
)
from omniduplex_native.api_asr_routes import asr_descriptor
from omniduplex_native.asr_stream_binding import committed_recognition
from omniduplex_native.api_asr_worker import ManagedASRRequestFailure
from omniduplex_native.api_asr import ASRConfig
from omniduplex_native.api_tts_profile import (
    catalog_model, listed_tts_model, preset_tts_models, voice_catalog_capabilities,
)

MODEL = "seed-asr-realtime-2.0"

class ModelContractTests(unittest.IsolatedAsyncioTestCase):
    def test_declared_stream_reservation_no_cross_provider_or_alias(self):
        self.assertEqual(asr_presets()["volcengine"], [MODEL])
        self.assertTrue(admitted_model("volcengine",MODEL))
        self.assertFalse(admitted_model("vllm",MODEL))
        self.assertFalse(admitted_model(None,MODEL))
        self.assertTrue(reserved_streaming_id(MODEL.upper()))
        self.assertFalse(admitted_model("vllm",MODEL.upper()))
        self.assertTrue(admitted_model("vllm","custom-asr"))
        self.assertFalse(streaming_model(MODEL.upper()))
        with self.assertRaises(ValueError):
            ASRConfig("vllm","http://127.0.0.1:8000/v1",MODEL)
        with self.assertRaises(ValueError):
            ASRConfig("volcengine","https://openspeech.bytedance.com","unregistered","key")

    def test_declared_model_parameters_and_bad_adapter(self):
        self.assertEqual(validated_parameters(MODEL,{"delay":"low"})["enable_itn"], True)
        with self.assertRaises(ValueError):
            validated_parameters(MODEL,{"enable_itn":1})
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            target=root/"volcengine"/"entry.yaml"
            target.parent.mkdir()
            entry=yaml.safe_load((model_root()/"volcengine"/f"{MODEL}.yaml").read_text())
            entry["model_properties"]["adapter"]="untrusted.module"
            target.write_text(yaml.safe_dump(entry))
            with self.assertRaises(ValueError):
                load_stream_models(root)
        self.assertTrue(local_asr_supported("Qwen/Qwen3-ASR-1.7B"))
        self.assertTrue(local_asr_supported("Qwen/Qwen3-ASR-0.6B"))
        self.assertFalse(local_asr_supported("Qwen/Qwen3-ASR-unknown"))
        self.assertEqual(local_asr_values({"temperature":0,"max_tokens":256}),{"temperature":0,"max_tokens":256})
        with self.assertRaises(ValueError):
            local_asr_values({"max_tokens":2049})

    async def test_malformed_reserved_route_does_not_fallback(self):
        for model in (MODEL,MODEL.upper()):
            route={"route":"oda_"+"1"*60,"connection_ref":"asr:some","model_id":model}
            with self.assertRaises(ValueError):
                asr_descriptor(route)
            with patch("omniduplex_native.api_asr_worker.committed_transcript",new_callable=AsyncMock) as batch:
                with self.assertRaises(ManagedASRRequestFailure):
                    await committed_recognition(object(),json.dumps(route),{})
                batch.assert_not_awaited()

    def test_tts_catalog_capabilities_and_legacy(self):
        self.assertEqual(set(preset_tts_models("qwen")),{"qwen3-tts-flash-realtime","qwen-audio-3.1-tts-flash","cosyvoice-v3.5-flash","cosyvoice-v3.5-plus"})
        self.assertEqual(catalog_model("qwen","cosyvoice-v2")[0],"cosyvoice")
        self.assertFalse(listed_tts_model("qwen","cosyvoice-v2"))
        self.assertFalse(listed_tts_model("openai","tts-1"))
        self.assertEqual(catalog_model("minimax","legacy-custom")[0],"minimax")
        self.assertFalse(listed_tts_model("minimax","legacy-custom"))
        self.assertTrue(listed_tts_model("vllm","custom-model"))
        self.assertEqual(voice_catalog_capabilities("volcengine","seed-icl-2.0")["voice_sources"],["clone","manual"])
        self.assertEqual(voice_catalog_capabilities("volcengine","doubao-seed-tts-3.0")["voice_catalog_credentials"],"ak_sk_project")
        self.assertEqual(voice_catalog_capabilities("qwen","cosyvoice-v3.5-plus")["voice_sources"],["account","manual"])
