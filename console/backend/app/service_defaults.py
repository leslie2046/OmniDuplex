"""Resolve environment overrides against the selected provider before admission."""
from .api_binding import is_local
from .models import ModelProvider, ProviderModel
from .model_schema import catalog, model_profile
from .session_defaults import SessionDefaults


def configured_defaults(cfg, db, mode, binding, *, thinking_override=None):
    # An absent mode preserves native pass-through for legacy SDK deployments.
    hosted = mode == "cascade" and binding is not None and not is_local(binding)
    configured = cfg.cascade_hosted_session_defaults if hosted else cfg.session_defaults.get(mode)
    if configured is None:
        return {}
    # Only explicit Console configuration may override Native deployment.
    # In particular, an empty object is not a request to replace GPU defaults.
    values = configured.model_dump(exclude_none=True, exclude_unset=True)
    if hosted:
        provider = db.get(ModelProvider, binding.provider_id) if binding.provider_id else None
        model = db.get(ProviderModel, binding.id) if provider else None
        profile = model_profile(provider.preset_id if provider else None, binding.model_id,
                                thinking=thinking_override if type(thinking_override) is bool else model.enable_thinking if model else False)
        for key in catalog().profiles[mode].parameters:
            rule = profile.overrides.get(key) or catalog().rules[key]
            if key not in profile.parameters:
                values.pop(key, None)
            elif key in values:
                bounded = min(rule.max, max(rule.min, values[key]))
                values[key] = int(bounded) if key == "max_tokens" else bounded
    return values


def display_defaults(cfg, mode, *, hosted=False):
    # Reference policy defaults for the application editor, not reported GPU
    # sampling. Unreported model values deliberately remain absent.
    values = dict(overlap_policy="barge_in_on_speech", vad_mode="semantic_vad",
                  silence_ms=500, output_audio=True, output_text=True, video_input=False,
                  max_tool_rounds=5, tool_result_timeout_s=30)
    if mode == "minicpm-o":
        return SessionDefaults()
    configured = cfg.cascade_hosted_session_defaults if hosted else cfg.session_defaults.get(mode)
    if configured:
        values.update(configured.model_dump(exclude_none=True, exclude_unset=True))
    return SessionDefaults.model_validate(values)
