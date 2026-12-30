from pathlib import Path
from shutil import copy

import pytest
import yaml
from fastapi import HTTPException
from pydantic import BaseModel

from app.model_schema import catalog, load_catalog, model_profile, validate_parameters
from app.provider_presets import PRESETS, TTS_ONLY_PRESETS


class Defaults(BaseModel):
    top_p: float | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    presence_penalty: float | None = None


def test_packaged_profiles():
    spec = catalog()
    assert set(spec.providers) == set(PRESETS) - TTS_ONLY_PRESETS
    assert all(spec.providers.values())
    assert model_profile("vllm", "qwen3.5-9b") is model_profile("vllm", "Qwen/Qwen3.5-9B")
    assert "推理" in model_profile("vllm", "qwen3.5-9b").features
    assert "多语言" in model_profile("vllm", "Qwen3-ASR-1.7B", "asr").features
    assert model_profile("vllm", "Qwen3-ASR-1.7B") is spec.profiles["hosted_llm"]
    assert model_profile("qwen", "qwen-plus-latest") is spec.providers["qwen"]["qwen-plus"]
    assert model_profile("qwen", "qwen-plus-custom") is spec.profiles["hosted_llm"]
    assert model_profile("xinference", "qwen-plus") is spec.profiles["hosted_llm"]
    assert model_profile("deepseek", "deepseek-reasoner").parameters == ["max_tokens"]
    assert "temperature" not in model_profile("deepseek", "deepseek-v4-pro", thinking=True).parameters


def test_provider_bounds():
    for value in (0.01, 1):
        validate_parameters(Defaults(temperature=value), "cascade", "minimax", "MiniMax-M2.5")
    for value in (0, 1.01):
        with pytest.raises(HTTPException) as error:
            validate_parameters(Defaults(temperature=value), "cascade", "minimax", "MiniMax-M2.5")
        assert error.value.status_code == 422
    assert catalog().rules["temperature"].max == 2
    with pytest.raises(HTTPException):
        validate_parameters(Defaults(presence_penalty=1), "cascade", "siliconflow", "Qwen/Qwen3-8B")


def test_dify_metadata_and_gateway_intersection():
    plus = model_profile("qwen", "qwen-plus-latest")
    assert plus.model_properties.context_size == 1_000_000
    assert plus.overrides["temperature"].default == 0.3
    assert plus.overrides["top_p"].max == 0.9
    assert plus.overrides["top_p"].help
    assert "enable_search" not in plus.parameters
    assert model_profile("qwen", "qwen3.8-flash").overrides["max_tokens"].max == 32768
    assert model_profile("minimax", "MiniMax-M4").parameters == ["max_tokens"]
    assert model_profile("xinference", "qwen3").overrides["max_tokens"].default == 512
    assert model_profile("vllm", "Qwen3.5-9B").model_properties.context_size is None
    assert model_profile("siliconflow", "Qwen/Qwen3-ASR-1.7B", "asr").model_properties.file_upload_limit == 50
    with pytest.raises(HTTPException):
        validate_parameters(Defaults(top_p=0.91), "cascade", "qwen", "qwen-plus")
    with pytest.raises(HTTPException):
        validate_parameters(Defaults(max_tokens=8193), "cascade", "qwen", "qwen-max")
    with pytest.raises(HTTPException):
        validate_parameters(Defaults(top_p=0.9), "cascade", "deepseek", "deepseek-v4-flash", thinking=True)


def test_all_effective_defaults_are_valid():
    for provider, entries in catalog().providers.items():
        for model, profile in entries.items():
            values = {k: r.default for k, r in profile.overrides.items()}
            validate_parameters(Defaults(**values), "cascade", provider, model)


@pytest.mark.parametrize("bad", ["alias", "range", "duplicate", "type", "stage", "template", "default"])
def test_invalid_preset(tmp_path, bad):
    root = Path(__file__).parents[1] / "app/providers"
    copy(root / "models.yaml", tmp_path)
    folder = tmp_path / "qwen"
    folder.mkdir()
    data = yaml.safe_load((root / "qwen/qwen-plus.yaml").read_text(encoding="utf8"))
    rule = data["parameter_rules"][0]
    if bad == "alias":
        data["aliases"] = ["QWEN-PLUS"]
    elif bad == "range":
        rule.update(min=3, max=4, default=3)
    elif bad == "duplicate":
        data["parameter_rules"].append(rule)
    elif bad == "type":
        rule["type"] = "int"
    elif bad == "stage":
        data["model_type"] = "speech2text"
    elif bad == "template":
        rule["use_template"] = "tts_language"
    else:
        rule["default"] = 3
    (folder / "foo.yaml").write_text(yaml.safe_dump(data), encoding="utf8")
    with pytest.raises(ValueError):
        load_catalog(tmp_path)


def test_streaming_asr_parameters_are_model_specific():
    from app.asr_parameters import validated_asr
    STREAM_MODEL = "seed-asr-realtime-2.0"
    profile = model_profile("volcengine", STREAM_MODEL, "asr")
    assert profile.model_properties.asr_mode == "streaming"
    defaults = validated_asr("volcengine", STREAM_MODEL, {})
    assert defaults == {"delay":"high", "enable_itn":True, "enable_punc":True,
                        "enable_ddc":False, "enable_accelerate_text":False}
    assert validated_asr("volcengine",STREAM_MODEL,{"delay":"low","output_zh_variant":"tw"}) == {
        **defaults, "delay":"low", "output_zh_variant":"tw"}
    for bad in ({"delay":"fast"},{"enable_itn":"true"},{"turn_detection":None},
                {"enable_nonstream":True},{"api_key":"private"}):
        with pytest.raises(ValueError):
            validated_asr("volcengine",STREAM_MODEL,bad)
    for preset, model in (("vllm",STREAM_MODEL),("siliconflow","Qwen/Qwen3-ASR-1.7B"),(None,None)):
        with pytest.raises(ValueError):
            validated_asr(preset,model,{"delay":"low"})
    assert model_profile("siliconflow","Qwen/Qwen3-ASR-1.7B","asr").model_properties.asr_mode=="non_streaming"


def test_stream_options_are_internal_and_signed():
    from types import SimpleNamespace
    from app.api_route_proof import ASR_ROUTE_FIELD, attach
    from app.protocol import native_event
    from app.session_defaults import SessionPolicy

    binding = SimpleNamespace(worker_route="oda_"+"a"*60,connection_ref="asr:model",
                              model_id="seed-asr-realtime-2.0")
    values={"delay":"low"}
    def internal(e):
        attach(e,binding,"fixture-secret",field=ASR_ROUTE_FIELD,asr_parameters=values)
    import json,base64
    wire=json.loads(native_event({"type":"session.update","session":{}},policy=SessionPolicy("cascade",{"asr_parameters":values}),internal_route=internal))
    extra=wire["session"]["extra_body"]
    assert "asr_parameters" not in extra
    claims=extra[ASR_ROUTE_FIELD].removeprefix("odr1_").split(".")[0]
    assert json.loads(base64.urlsafe_b64decode(claims+"="*(-len(claims)%4)))["parameters"]==values
    with pytest.raises(ValueError):
        native_event({"type":"session.update","session":{"extra_body":{"asr_parameters":values}}})


def test_local_asr_yaml_bounds_and_partial_overrides():
    from app.asr_parameters import validated_local_asr
    rules = {v.name:v for v in catalog().profiles["local_asr"].asr_parameters}
    assert (rules["temperature"].min,rules["temperature"].max)==(0,2)
    assert (rules["max_tokens"].min,rules["max_tokens"].max)==(1,2048)
    assert rules["temperature"].default == 0 and rules["max_tokens"].default == 256
    assert validated_local_asr({}) == {}
    assert validated_local_asr({"temperature":0.3})=={"temperature":0.3}
    assert validated_local_asr({"max_tokens":512})=={"max_tokens":512}
    for invalid in ({"max_tokens":2.5},{"max_tokens":0},{"temperature":True},{"temperature":float("nan")},{"temperature":2.1},{"delay":"low"}):
        with pytest.raises(ValueError):
            validated_local_asr(invalid)


def test_hosted_realtime_sdk_sampling_uses_admitted_model_profile():
    import json
    from app.protocol import native_event
    from app.session_defaults import SessionPolicy

    def wire(profile, session, policy=None):
        return json.loads(native_event({"type":"session.update","session":session},
                                       llm_profile=profile, hosted_llm=True, policy=policy))
    qwen = model_profile("qwen", "qwen-plus")
    accepted = wire(qwen, {"temperature":0.3,"extra_body":{"top_p":0.8},"max_tokens":128})
    assert accepted["session"]["extra_body"]["top_p"]==0.8
    assert accepted["session"]["max_tokens"]==128
    for invalid in ({"extra_body":{"top_p":0.91}},{"temperature":True},{"max_tokens":3.5},
                    {"extra_body":{"top_k":10}}):
        with pytest.raises(ValueError):
            wire(qwen,invalid,SessionPolicy("cascade",{"temperature":0,"allow_override":False}))
    deepseek = model_profile("deepseek","deepseek-v4-pro",thinking=True)
    with pytest.raises(ValueError):
        wire(deepseek,{"temperature":0.2})
    assert wire(deepseek,{"max_tokens":64})["session"]["max_tokens"]==64
    with pytest.raises(ValueError):
        wire(qwen,{},SessionPolicy("cascade",{"top_p":0.95}))


def test_tts_catalog_capabilities_follow_admitted_manifest():
    from app.tts_catalog import adapter_for, listed_tts_model, voice_catalog_capabilities, preset_tts_models

    icl = voice_catalog_capabilities("volcengine", "seed-icl-2.0")
    assert set(icl["voice_sources"]) == {"clone", "manual"}
    assert icl["voice_sync"] and icl["voice_catalog_credentials"] == "ak_sk_project"
    seed3 = voice_catalog_capabilities("volcengine", "doubao-seed-tts-3.0")
    assert set(seed3["voice_sources"]) == {"system", "clone", "manual"}
    assert seed3["voice_sync"]
    assert adapter_for("qwen", "cosyvoice-v2")
    assert not listed_tts_model("qwen", "cosyvoice-v2")
    assert "cosyvoice-v2" not in preset_tts_models("qwen")
    assert listed_tts_model("vllm", "custom-model")
    assert not listed_tts_model("openai", "tts-1")


def test_thinking_schema_explicit_defaults_and_scope():
    from app.session_defaults import SessionDefaults
    from omniduplex_native.llm_thinking_profiles import profile_for, validate_overrides
    p = model_profile("deepseek", "deepseek-flash", thinking=None)
    assert {r.name: r.default for r in p.llm_thinking_parameters} == {
        "enable_thinking": False, "reasoning_effort": "high"}
    assert not model_profile("unknown", "deepseek-flash").llm_thinking_parameters
    vals = SessionDefaults(llm_thinking_parameters={"enable_thinking": False})
    assert vals.model_dump(exclude_none=True, exclude_unset=True)["llm_thinking_parameters"] == {"enable_thinking": False}
    assert "llm_thinking_parameters" not in SessionDefaults().model_dump(exclude_none=True, exclude_unset=True)
    assert validate_overrides(profile_for("deepseek","deepseek-flash"), vals.llm_thinking_parameters) == {"enable_thinking": False}
    with pytest.raises(ValueError):
        validate_overrides(profile_for("deepseek","deepseek-flash"), {"enable_thinking": 1})
    with pytest.raises(ValueError):
        validate_overrides(profile_for("deepseek","deepseek-flash"), {"enable_thinking": False, "reasoning_effort": "high"})


@pytest.mark.parametrize("inherited", [False, True])
def test_thinking_sampling_views_match_effective_validation(inherited):
    from app.session_defaults import SessionDefaults
    selected = model_profile("deepseek", "deepseek-flash", thinking=inherited)
    pair = selected.llm_thinking_sampling
    assert pair is not None
    assert "temperature" in pair.disabled.parameters
    assert "temperature" not in pair.enabled.parameters
    for enabled, view in ((False, pair.disabled), (True, pair.enabled)):
        effective = model_profile("deepseek", "deepseek-flash", thinking=enabled)
        assert view.parameters == effective.parameters
        assert view.overrides == effective.overrides
        value = SessionDefaults(temperature=.7, llm_thinking_parameters={"enable_thinking": enabled})
        if enabled:
            with pytest.raises(HTTPException, match="unsupported_session_defaults"):
                validate_parameters(value, "cascade", "deepseek", "deepseek-flash", thinking=True)
        else:
            validate_parameters(value, "cascade", "deepseek", "deepseek-flash", thinking=False)
        # Clearing only the incompatible override makes ON valid and retains the
        # explicit app toggle; we never silently remove the saved value.
        cleared = SessionDefaults(llm_thinking_parameters={"enable_thinking": enabled})
        validate_parameters(cleared, "cascade", "deepseek", "deepseek-flash", thinking=enabled)


def test_local_asr_default_identity_is_declared_and_not_catalog_order():
    from app.asr_parameters import local_asr_model, validated_local_asr
    from app.protocol import NATIVE_MODEL
    from unittest.mock import patch
    assert local_asr_model() == NATIVE_MODEL == "Qwen/Qwen3-ASR-0.6B"
    older = "Qwen/Qwen3-ASR-1.7B"
    with patch("app.asr_parameters.local_asr_profile", return_value=((older, NATIVE_MODEL), {})):
        assert local_asr_model() == NATIVE_MODEL
    with patch("app.asr_parameters.local_asr_profile", return_value=((older,), {})):
        import pytest
        with pytest.raises(ValueError, match="undeclared"):
            local_asr_model()
    assert validated_local_asr({"temperature": 0, "max_tokens": 256}) == {"temperature": 0, "max_tokens": 256}


def test_local_tts_style_capability_is_exact_and_saved_values_are_not_normalized():
    from app.protocol import validate_local_tts_style
    from app.session_defaults import SessionDefaults
    from unittest.mock import patch
    small = "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"
    large = "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
    defaults = SessionDefaults(tts_instruct="Speak gently")
    for model, supported in [(small, False), (large, True)]:
        with patch("app.protocol.NATIVE_TTS_MODEL", model):
            catalog.cache_clear()
            try:
                assert ("tts_instruct" in catalog().profiles["cascade_tts"].parameters) is supported
                assert "tts_instruct" in catalog().profiles["tts"].parameters
                validate_local_tts_style(None)
                validate_local_tts_style("   ")
                if supported:
                    validate_local_tts_style(defaults.tts_instruct)
                else:
                    with pytest.raises(ValueError, match="unsupported_local_tts_instructions"):
                        validate_local_tts_style(defaults.tts_instruct)
                assert defaults.tts_instruct == "Speak gently"
            finally:
                catalog.cache_clear()


def test_explicit_local_deployment_model_selection(monkeypatch):
    from app.protocol import _local_model
    models = ("0.6B", "1.7B")
    monkeypatch.delenv("OMNI_LOCAL_ASR_MODEL", raising=False)
    assert _local_model("OMNI_LOCAL_ASR_MODEL", models) == "0.6B"
    monkeypatch.setenv("OMNI_LOCAL_ASR_MODEL", "1.7B")
    assert _local_model("OMNI_LOCAL_ASR_MODEL", models) == "1.7B"
    monkeypatch.setenv("OMNI_LOCAL_ASR_MODEL", "")
    with pytest.raises(ValueError, match="unsupported OMNI_LOCAL_ASR_MODEL"):
        _local_model("OMNI_LOCAL_ASR_MODEL", models)


def test_local_tts_reference_voices_are_exact_manifest_defaults():
    from omniduplex_native.api_tts_profile import voice_profile
    defaults = catalog().local_tts_default_voices
    for size in ("0.6B", "1.7B"):
        model = f"Qwen/Qwen3-TTS-12Hz-{size}-CustomVoice"
        assert defaults[model] == voice_profile("native_qwen3_tts", model)["default_voice"] == "vivian"
    assert "unknown" not in defaults
