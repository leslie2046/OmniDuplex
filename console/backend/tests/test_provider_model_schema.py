from pathlib import Path
from shutil import copy

import pytest
from fastapi import HTTPException
from pydantic import BaseModel

from app.model_schema import catalog, load_catalog, model_profile, validate_parameters
from app.provider_presets import PRESETS


class Defaults(BaseModel):
    temperature: float | None = None
    presence_penalty: float | None = None


def test_packaged_profiles():
    spec = catalog()
    assert set(spec.providers) == set(PRESETS)
    assert all(spec.providers.values())
    assert model_profile("vllm", "qwen3.5-9b") is model_profile("vllm", "Qwen/Qwen3.5-9B")
    assert "推理" in model_profile("vllm", "qwen3.5-9b").features
    assert "多语言" in model_profile("vllm", "Qwen3-ASR-1.7B", "asr").features
    assert model_profile("vllm", "Qwen3-ASR-1.7B") is spec.profiles["cascade-api"]
    assert model_profile("qwen", "qwen-plus-latest") is spec.providers["qwen"]["qwen-plus"]
    assert model_profile("qwen", "qwen-plus-custom") is spec.profiles["cascade-api"]
    assert model_profile("xinference", "qwen-plus") is spec.profiles["cascade-api"]
    assert model_profile("deepseek", "deepseek-reasoner").parameters == ["max_tokens"]
    assert "temperature" not in model_profile("deepseek", "deepseek-v4-pro", thinking=True).parameters


def test_provider_bounds():
    for value in (0.01, 1):
        validate_parameters(Defaults(temperature=value), "cascade-api", "minimax", "MiniMax-M2.5")
    for value in (0, 1.01):
        with pytest.raises(HTTPException) as error:
            validate_parameters(Defaults(temperature=value), "cascade-api", "minimax", "MiniMax-M2.5")
        assert error.value.status_code == 422
    assert catalog().rules["temperature"].max == 2
    with pytest.raises(HTTPException):
        validate_parameters(Defaults(presence_penalty=1), "cascade-api", "siliconflow", "Qwen/Qwen3-8B")


@pytest.mark.parametrize("extra", ["aliases: [FOO]", "limits: {temperature: {max: 3}}", "limits: {top_p: {max: 1}}"])
def test_invalid_preset(tmp_path, extra):
    copy(Path(__file__).parents[1] / "app/providers/models.yaml", tmp_path)
    folder = tmp_path / "qwen"
    folder.mkdir()
    (folder / "foo.yaml").write_text(
        f"model: foo\nkind: llm\nfeatures: [chat]\nparameters: [temperature]\n{extra}\n", encoding="utf8")
    with pytest.raises(ValueError):
        load_catalog(tmp_path)
