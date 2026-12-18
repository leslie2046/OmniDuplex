"""Resolve environment overrides against the selected provider before admission."""
from .models import ModelProvider, ProviderModel
from .model_schema import catalog, model_profile
from .session_defaults import SessionDefaults


def configured_defaults(cfg, db, mode, binding):
    # An absent mode preserves native pass-through for legacy SDK deployments.
    if mode not in cfg.session_defaults:
        return {}
    values = display_defaults(cfg, mode).model_dump(exclude_none=True)
    if mode == "cascade-api" and binding:
        provider = db.get(ModelProvider, binding.provider_id) if binding.provider_id else None
        model = db.get(ProviderModel, binding.id) if provider else None
        profile = model_profile(provider.preset_id if provider else None, binding.model_id,
                                thinking=model.enable_thinking if model else False)
        for key in catalog().profiles[mode].parameters:
            rule = profile.overrides.get(key) or catalog().rules[key]
            if key not in profile.parameters:
                values.pop(key, None)
            elif key in values:
                bounded = min(rule.max, max(rule.min, values[key]))
                values[key] = int(bounded) if key == "max_tokens" else bounded
    return values


def display_defaults(cfg, mode):
    # Native deployment defaults. Unbounded history and empty prompts stay unset.
    values = dict(overlap_policy="barge_in_on_speech", vad_mode="semantic_vad",
                  silence_ms=500, output_audio=True, output_text=True, video_input=False,
                  max_tool_rounds=5, tool_result_timeout_s=30,
                  tts_speaker="Vivian", tts_language="Chinese")
    if mode == "cascade-api":
        values.update(temperature=.7, max_tokens=1024, top_p=1, presence_penalty=0)
    if mode == "cascade-local":
        values.update(temperature=.7, max_tokens=1024, top_p=.8, top_k=20,
                      min_p=0, presence_penalty=0, repetition_penalty=1)
    elif mode == "aura":
        values.update(temperature=.2, max_tokens=1025, top_p=1, top_k=-1, min_p=0)
    configured = cfg.session_defaults.get(mode)
    if configured:
        values.update(configured.model_dump(exclude_none=True))
    return SessionDefaults.model_validate(values)
