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
    catalog_model, listed_tts_model, load_provider_catalog, preset_tts_models, voice_catalog_capabilities,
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

    def test_qianwen_declarations_fail_closed(self):
        asr = Path("qwen/qwen-audio-4-asr-streaming.yaml")
        tts = Path("qwen/tts/qwen-audio-4-tts.yaml")
        for path, field, value in (
            (asr, ("parameter_rules", 1, "default"), 800.0),
            (asr, ("parameter_rules", 1, "min"), 199),
            (asr, ("parameter_rules", 1, "max"), 6001),
            (asr, ("parameter_rules", 0, "name"), "vad_model"),
            (asr, ("model_properties", "adapter"), "volcengine_realtime"),
            (asr, ("platforms",), ["bailian_beijing", "unknown"]),
            (tts, ("platforms",), []),
            (tts, ("platforms",), ["bailian_beijing", "bailian_beijing"]),
            (tts, ("platforms",), "other"),
            (tts, ("streaming_input",), False),
            (tts, ("voice_sync",), True),
            (tts, ("default_voice",), "other"),
            (tts, ("parameters", "instructions", "han_weight"), 1),
            (tts, ("parameters", "language", "options"), ["en", "en"]),
        ):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as folder:
                raw = yaml.safe_load((model_root()/path).read_text())
                node = raw
                for key in field[:-1]:
                    node = node[key]
                node[field[-1]] = value
                target = Path(folder)/path
                target.parent.mkdir(parents=True)
                target.write_text(yaml.safe_dump(raw))
                loader = load_stream_models if path == asr else load_provider_catalog
                with self.assertRaises(ValueError):
                    loader(Path(folder))

    def test_qianwen_tts_uses_only_platform_endpoints_and_weighted_prompt_limit(self):
        from omniduplex_native.api_tts import settings_from_config
        env = {"OMNI_TTS_API_PROVIDER":"qwen_audio", "OMNI_TTS_API_MODEL":"qwen-audio-4-tts",
               "OMNI_TTS_API_KEY":"fixture"}
        for endpoint in ("", "wss://dashscope-intl.aliyuncs.com/api-ws/v1/inference",
                         "wss://cn-beijing.maas.qianwenaiapi.com.example/api-ws/v1/inference",
                         "wss://ws-test.ap-southeast-1.maas.aliyuncs.com/api-ws/v1/inference",
                         "wss://ws-test.cn-beijing.maas.aliyuncs.com/api-ws/v1/inference?query",
                         "wss://dashscope.aliyuncs.com/api-ws/v1/other",
                         "wss://user@dashscope.aliyuncs.com/api-ws/v1/inference"):
            with self.assertRaises(ValueError):
                settings_from_config(dict(env, OMNI_TTS_API_ENDPOINT=endpoint))
        with self.assertRaises(ValueError):
            settings_from_config(env)
        for host in ("maas.qianwenaiapi.com", "cn-beijing.maas.qianwenaiapi.com",
                     "dashscope.aliyuncs.com", "ws-test.cn-beijing.maas.aliyuncs.com",
                     "llm-test.cn-beijing.maas.aliyuncs.com"):
            env["OMNI_TTS_API_ENDPOINT"] = f"wss://{host}/api-ws/v1/inference"
            prompt = "字"*49 + "ab"
            params = {"language":"no", "instructions":prompt}
            profile, voice, language, instruction, mode, _ = settings_from_config(
                dict(env, OMNI_TTS_API_PARAMETERS=json.dumps(params)))
            self.assertEqual(profile.endpoint, env["OMNI_TTS_API_ENDPOINT"])
            self.assertEqual((voice, language, instruction, mode), ("longanhuan_v4", "no", prompt, "delta"))
            self.assertTrue(profile.streaming_input and profile.streaming_output and profile.session_reuse)
            with self.assertRaises(ValueError):
                settings_from_config(dict(env, OMNI_TTS_API_INSTRUCTIONS=prompt+"a"))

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
        self.assertEqual(set(preset_tts_models("qwen")),{"qwen-audio-4-tts","qwen3-tts-flash-realtime","qwen-audio-3.1-tts-flash","cosyvoice-v3.5-flash","cosyvoice-v3.5-plus"})
        self.assertEqual(catalog_model("qwen","cosyvoice-v2")[0],"cosyvoice")
        self.assertFalse(listed_tts_model("qwen","cosyvoice-v2"))
        self.assertFalse(listed_tts_model("openai","tts-1"))
        self.assertEqual(catalog_model("minimax","legacy-custom")[0],"minimax")
        self.assertFalse(listed_tts_model("minimax","legacy-custom"))
        self.assertTrue(listed_tts_model("vllm","custom-model"))
        self.assertEqual(voice_catalog_capabilities("volcengine","seed-icl-2.0")["voice_sources"],["clone","manual"])
        self.assertEqual(voice_catalog_capabilities("volcengine","doubao-seed-tts-3.0")["voice_catalog_credentials"],"ak_sk_project")
        self.assertEqual(voice_catalog_capabilities("qwen","cosyvoice-v3.5-plus")["voice_sources"],["account","manual"])
