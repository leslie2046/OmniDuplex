"""Resolve the configuration needed by the Head's direct judge path."""
from collections.abc import Mapping
from types import SimpleNamespace


def resolve_judge_config(stage):
    """Adapt deployment inputs to the upstream JudgeSpec/tokenizer contract."""
    mc = stage.model_config
    if getattr(mc, "hf_config", None) is not None:
        return mc

    from vllm.transformers_utils.config import get_config

    load = stage.load_config
    overrides = mc.hf_overrides
    kwargs = {}
    if mc.hf_token is not None:
        kwargs["token"] = mc.hf_token
    if isinstance(overrides, Mapping):
        kwargs["hf_overrides_kw"] = dict(overrides)
    elif callable(overrides):
        kwargs["hf_overrides_fn"] = overrides
    elif overrides is not None:
        raise ValueError("Unsupported judge hf_overrides")
    hf_config = get_config(
        mc.hf_config_path or mc.model,
        trust_remote_code=mc.trust_remote_code,
        revision=mc.revision,
        code_revision=mc.code_revision,
        config_format=load.config_format or "auto",
        **kwargs,
    )
    return SimpleNamespace(
        hf_config=hf_config,
        model=mc.model,
        tokenizer=load.tokenizer or mc.model,
        tokenizer_revision=mc.tokenizer_revision or mc.revision,
        tokenizer_mode=load.tokenizer_mode,
        trust_remote_code=mc.trust_remote_code,
        code_revision=mc.code_revision,
        skip_tokenizer_init=load.skip_tokenizer_init,
        runner_type="generate",
    )
