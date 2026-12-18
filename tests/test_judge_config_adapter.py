"""Regression coverage for the Head's lightweight judge configuration."""
from types import SimpleNamespace
from unittest.mock import patch

from omniduplex_native.judge_config import resolve_judge_config
from vllm_omni.config.omni_config import OmniStageModelConfig, OmniStageLoadConfig
from vllm_omni.engine.duplex.response_judge import JudgeSpec, _chat_prompt


def test_lightweight_judge_config():
    overrides = {"response_judge": {"format": "chat_yes_no", "user_template": "{transcript}"}}
    mc = OmniStageModelConfig(model="judge", revision="rev", hf_overrides=overrides)
    stage = SimpleNamespace(model_config=mc, load_config=OmniStageLoadConfig(tokenizer="judge-tokenizer"))
    hf = SimpleNamespace(response_judge=overrides["response_judge"])
    with patch("vllm.transformers_utils.config.get_config", return_value=hf) as get_config:
        config = resolve_judge_config(stage)
    assert get_config.call_args.kwargs["hf_overrides_kw"] == overrides
    assert config.tokenizer == "judge-tokenizer"
    assert config.tokenizer_revision == "rev"
    spec = JudgeSpec.for_model_config(config)
    assert spec.format == "chat_yes_no"
    assert JudgeSpec.for_model_config(config) is spec
    with patch("vllm.tokenizers.cached_tokenizer_from_config") as tokenizer:
        tokenizer.return_value.apply_chat_template.return_value = "rendered"
        assert _chat_prompt(spec, "hello", config) == {"prompt": "rendered"}
        tokenizer.assert_called_once_with(config)
        assert tokenizer.return_value.apply_chat_template.call_args.args[0][-1]["content"] == "hello"


def test_full_config_is_preserved():
    config = SimpleNamespace(hf_config=object())
    assert resolve_judge_config(SimpleNamespace(model_config=config)) is config
