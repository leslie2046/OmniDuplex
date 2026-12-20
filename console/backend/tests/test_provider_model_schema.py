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
