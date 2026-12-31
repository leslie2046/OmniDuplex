"""Model-scoped voice directory and TTS binding shared by Console and the API worker."""
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import re
import sys
from pathlib import Path
from typing import Literal
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .api_binding import Binding, binding_is_current, monitor_rows, RouteValidation, validation_digest
from .access import lock_access
from .models import ModelProvider, ProviderModel, ProviderVoice
from .provider_credentials import CredentialError, decrypt, model_identity, key_fingerprint
from .provider_presets import compatible_origin, configured

# The Console image installs these same modules from plugins/. Local exports and
# tests run from console/backend, so include the checkout's plugin directory.
plugins = Path(__file__).resolve().parents[3] / "plugins"
if plugins.is_dir():
    sys.path.append(str(plugins))
from omniduplex_native.api_tts import settings_from_config
from omniduplex_native.qianwen_api import audio_endpoint
from omniduplex_native.api_tts_profile import (parameter_rules, provider_catalog, resolve_parameters, voice_profile,
    catalog_model, listed_tts_model, preset_tts_models, tts_presets, voice_catalog_capabilities)

REF = "tts:"
ROUTE = re.compile(r"odt_[0-9a-f]{60}")
ParameterValue = str | bool | int | float
def voice_sync_scope(provider, model):
    # Scope the persisted catalog to the effective account and regional endpoint.
    value = json.dumps([provider.base_url, model.model_id, model.credential_ciphertext or provider.credential_ciphertext])
    if getattr(provider, "preset_id", None) == "volcengine" and getattr(provider, "voice_catalog_ciphertext", None):
        value += json.dumps(provider.voice_catalog_ciphertext)
    return hashlib.sha256(value.encode()).hexdigest()


def voice_snapshot(provider, model):
    snapshot = model.tts_voice_snapshot
    return snapshot if snapshot and snapshot["scope"] == voice_sync_scope(provider, model) else None


def tts_api_key(cfg, p, m, *, observe_key=None):
    ciphertext = m.credential_ciphertext or p.credential_ciphertext
    return decrypt(cfg.provider_key_dir, p.issuer, model_identity(p.id, m.id) if m.credential_ciphertext else p.id,
                   ciphertext, **({"observe_key": observe_key} if observe_key is not None else {})) if ciphertext else ""


class XfyunCredentialError(ValueError):
    """The stored Xfyun credential is missing required fields or has invalid values."""


def credential_fields(raw, keys):
    try:
        credentials = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError("Invalid credential fields") from None
    if not isinstance(credentials, dict) or set(credentials) != keys or not all(
            isinstance(value, str) and value.strip() and value.isascii() and value.isprintable()
            for value in credentials.values()):
        raise ValueError("Invalid credential fields")
    return credentials


def xfyun_credentials(raw):
    try:
        return credential_fields(raw, {"app_id", "key", "secret"})
    except ValueError:
        raise XfyunCredentialError from None


class VoiceView(BaseModel):
    id: str
    name: str
    preset: bool
    default: bool = False
    references: int = 0
    source: Literal["system", "clone", "account", "manual"] | None = None


class TTSParameter(BaseModel):
    label: str
    type: str
    default: ParameterValue | None
    options: list[ParameterValue] | None = None
    min: float | None = None
    max: float | None = None
    exclusive_min: bool = False
    unit: str | None = None
    max_length: int | None = None
    han_weight: int | None = None
    description: str | None = None
    example: str | None = None
    voices: list[str] | None = None


class TTSChoice(BaseModel):
    id: str
    model_id: str
    alias: str
    provider_name: str
    default_voice: str | None
    voices: list[VoiceView]
    parameters: dict[str, TTSParameter]


def adapter_for(preset, model):
    match = catalog_model(preset, model)
    return match[0] if match else None


def ensure_tts_presets(db, provider):
    presets = preset_tts_models(provider.preset_id)
    if not presets or provider.connection_ref is not None:
        return
    existing = db.execute(select(ProviderModel.kind, ProviderModel.model_id, ProviderModel.alias)
                          .where(ProviderModel.provider_id == provider.id)).all()
    ids = {row.model_id for row in existing if row.kind == "tts"}
    aliases = {row.alias for row in existing}
    for model_id in presets:
        if model_id in ids or not compatible_origin(provider.preset_id, provider.base_url, "tts", model_id):
            continue
        alias = model_id
        suffix = 1
        while alias in aliases:
            tag = f" · TTS {suffix}"
            alias = model_id[:120 - len(tag)] + tag
            suffix += 1
        db.add(ProviderModel(id="pm_" + uuid4().hex, provider_id=provider.id,
                             model_id=model_id, alias=alias, kind="tts"))
        aliases.add(alias)


def initialize_tts_presets(engine, cfg):
    with Session(engine) as db, db.begin():
        lock_access(db)
        providers = db.scalars(select(ModelProvider).where(ModelProvider.issuer == cfg.oidc_issuer,
                    ModelProvider.preset_id.in_(tuple(tts_presets())))).all()
        for provider in providers:
            ensure_tts_presets(db, provider)


def official_voices(profile):
    return [VoiceView(id=vid, name=profile.get("voice_names", {}).get(vid, vid), preset=True, default=vid == profile.get("default_voice"))
            for vid in profile.get("voices", ())]


def voice_directory(db, model, provider, adapter):
    profile = voice_profile(adapter, model.model_id)
    snapshot = voice_snapshot(provider, model)
    synced = {voice["id"]: VoiceView.model_validate(voice) for voice in snapshot["voices"]} if snapshot else {}
    # MiniMax supplies the system directory. Keep bundled voices until the first successful refresh.
    replace_system = snapshot and (adapter == "minimax" or (adapter == "volcengine_seed3" and any(v.source == "system" for v in synced.values())))
    presets = [] if replace_system else profile.get("voices", [])
    voices = {voice.id: voice for voice in official_voices({**profile, "voices": presets})}
    voices.update(synced)
    rows = db.scalars(select(ProviderVoice).where(ProviderVoice.model_id == model.id)
                      .order_by(ProviderVoice.created_at, ProviderVoice.voice_id))
    for row in rows:
        if row.hidden:
            voices.pop(row.voice_id, None)
        elif row.voice_id in voices:
            voices[row.voice_id].name = row.name
        else:
            voices[row.voice_id] = VoiceView(id=row.voice_id, name=row.name, preset=False)
    voices = list(voices.values())
    preferred = (snapshot.get("default") if snapshot else None) or profile.get("default_voice")
    default = preferred if any(voice.id == preferred for voice in voices) else (voices[0].id if voices else None)
    for voice in voices:
        voice.default = voice.id == default
    return voices, default


def voice_selection(db, model, provider, adapter, requested):
    """Resolve default + requested membership without building UI voice objects.

    Stored catalog entries originate in VoiceView.model_dump(). If an older or
    unexpected representation needs Pydantic coercion, retain the original
    directory path instead of guessing membership or changing availability.
    """
    profile = voice_profile(adapter, model.model_id)
    snapshot = voice_snapshot(provider, model)
    synced = {}
    if snapshot:
        for voice in snapshot["voices"]:
            if (not isinstance(voice, dict) or type(voice.get("id")) is not str
                    or type(voice.get("name")) is not str or type(voice.get("preset")) is not bool
                    or type(voice.get("default", False)) is not bool
                    or type(voice.get("references", 0)) is not int
                    or voice.get("source") not in (None, "system", "clone", "account", "manual")):
                voices, default = voice_directory(db, model, provider, adapter)
                chosen = default if requested is None else requested
                return default, chosen if any(v.id == chosen for v in voices) else None
            synced[voice["id"]] = voice.get("source")
    replace_system = snapshot and (adapter == "minimax" or (
        adapter == "volcengine_seed3" and "system" in synced.values()))
    ids = dict.fromkeys(() if replace_system else profile.get("voices", ()))
    ids.update(synced)
    for voice_id, hidden in db.execute(select(ProviderVoice.voice_id, ProviderVoice.hidden)
            .where(ProviderVoice.model_id == model.id)
            .order_by(ProviderVoice.created_at, ProviderVoice.voice_id)):
        if hidden:
            ids.pop(voice_id, None)
        elif voice_id not in ids:
            ids[voice_id] = None
    preferred = (snapshot.get("default") if snapshot else None) or profile.get("default_voice")
    default = preferred if isinstance(preferred, str) and preferred in ids else next(iter(ids), None)
    chosen = default if requested is None else requested
    return default, chosen if chosen in ids else None


def choice(db, m, p):
    adapter = adapter_for(p.preset_id, m.model_id)
    voices, default = voice_directory(db, m, p, adapter)
    rules = parameter_rules(adapter, m.model_id)
    for voice in voices:
        rules.update(parameter_rules(adapter, m.model_id, voice.id))
    return TTSChoice(id=m.id, model_id=m.model_id, alias=m.alias, provider_name=p.name,
                     default_voice=default, voices=voices, parameters=rules)


@dataclass(frozen=True)
class _TTSCandidate:
    # Request-local only. In particular do not include the resolved key or
    # private voice directory in repr, persist it, or share it across requests.
    model: ProviderModel = field(repr=False)
    provider: ModelProvider = field(repr=False)
    adapter: str
    voices: list[VoiceView] = field(repr=False)
    default_voice: str = field(repr=False)
    checked_key: str | None = field(default=None, repr=False)


def _tts_rows(db, cfg, model_id=None):
    if not cfg.cascade_managed_upstream:
        return
    query = (select(ProviderModel, ModelProvider).join(ModelProvider, ModelProvider.id == ProviderModel.provider_id)
             .where(ModelProvider.issuer == cfg.oidc_issuer, ModelProvider.enabled,
                    ProviderModel.kind == "tts", ProviderModel.enabled))
    if model_id is not None:
        query = query.where(ProviderModel.id == model_id)
    yield from db.execute(query.order_by(ModelProvider.name, ProviderModel.alias))


def _available_tts_candidates(db, cfg, model_id=None, *, existing_model_id=None, observe_validation=None):
    for m, p in _tts_rows(db, cfg, model_id):
        if model_id is None and m.id != existing_model_id and not listed_tts_model(p.preset_id, m.model_id):
            continue
        adapter = adapter_for(p.preset_id, m.model_id)
        if not adapter or not configured(p, m):
            continue
        voices, default = voice_directory(db, m, p, adapter)
        if not default:
            continue
        checked_key = None
        key_digests = []
        if adapter == "volcengine_seed3":
            try:
                checked_key = tts_api_key(cfg, p, m,
                                          **({"observe_key": key_digests.append} if observe_validation is not None else {}))
                if not checked_key or checked_key.lstrip().startswith("{"):
                    continue
            except CredentialError:
                continue
        if observe_validation is not None:
            observe_validation(RouteValidation(validation_digest(m, p),
                                               key_digests[0] if key_digests else None))
        yield _TTSCandidate(m, p, adapter, voices, default, checked_key)


def available_tts(db, cfg, model_id=None, *, existing_model_id=None):
    # Preserve the original public iterator shape and all availability checks.
    for candidate in _available_tts_candidates(db, cfg, model_id, existing_model_id=existing_model_id):
        yield candidate.model, candidate.provider


def binding_for(cfg, m, p):
    snapshot = json.dumps([p.issuer, p.id, p.version, m.id, m.version, m.kind,
                           m.model_id, cfg.cascade_managed_upstream], separators=(",", ":")).encode()
    identity = hmac.new(cfg.cascade_route_secret.get_secret_value().encode(),
                        b"omniduplex-managed-tts-v1\0" + snapshot, hashlib.sha256).hexdigest()[:60]
    return Binding(m.id, p.id, p.version, m.version, m.model_id, m.alias, p.name,
                   cfg.cascade_managed_upstream, REF + m.id, "odt_" + identity)


def resolve_tts(db, cfg, app, llm_binding, *, observe_validation=None):
    if (not app.tts_model_id or app.model != "cascade" or llm_binding is None
            or llm_binding.upstream != cfg.cascade_managed_upstream):
        return None
    selected = next(_available_tts_candidates(db, cfg, app.tts_model_id,
                                              observe_validation=observe_validation), None)
    return binding_for(cfg, selected.model, selected.provider) if selected else None


def recheck_tts(db, cfg, app, llm_binding, binding, validation):
    if (binding is None or validation is None or app.tts_model_id != binding.id
            or app.model != "cascade" or llm_binding is None
            or llm_binding.upstream != cfg.cascade_managed_upstream
            or binding.upstream != cfg.cascade_managed_upstream):
        return resolve_tts(db, cfg, app, llm_binding) == binding
    rows = monitor_rows(db, cfg, binding, "tts")
    if rows is None:
        return False
    m, p = rows
    adapter = adapter_for(p.preset_id, m.model_id)
    if not adapter or not configured(p, m):
        return False
    if (validation_digest(m, p) == validation.metadata_digest
            and (adapter != "volcengine_seed3"
                 or (validation.key_digest is not None
                     and key_fingerprint(cfg.provider_key_dir, p.issuer) == validation.key_digest))):
        # Voice refresh/add/hide/delete are versioned model mutations. The
        # admitted directory remains valid for this exact revision. No voice
        # objects, credential values or upstream configuration are cached.
        return binding_for(cfg, m, p) == binding
    return resolve_tts(db, cfg, app, llm_binding) == binding


def validated_tts(db, cfg, model_id, parameters, *, new_binding=False):
    if len(parameters) > 20:
        raise ValueError("Too many TTS parameters")
    selected = next(available_tts(db, cfg, model_id), None)
    if selected is None:
        raise ValueError("TTS model unavailable")
    m, p = selected
    if new_binding and not listed_tts_model(p.preset_id, m.model_id):
        raise ValueError("TTS model unavailable")
    return validate_choice(choice(db, m, p), adapter_for(p.preset_id, m.model_id), parameters)


def validate_choice(selected, adapter, parameters):
    values = dict(parameters)
    voice = values.pop("voice", selected.default_voice)
    if voice not in {item.id for item in selected.voices}:
        raise ValueError("Unsupported TTS voice")
    resolve_parameters(adapter, selected.model_id, voice, values)
    return parameters


def upstream_env(cfg, m, p, selected):
    return _upstream_env(cfg, m, p, adapter_for(p.preset_id, m.model_id), selected.default_voice)


def _upstream_env(cfg, m, p, adapter, default_voice, *, checked_key=None, observe_key=None):
    if not adapter or not configured(p, m) or not default_voice:
        raise ValueError("TTS model unavailable")
    # Only the same request's Seed3 candidate has already decrypted/validated
    # this specific provider/model version. Other providers decrypt exactly once.
    key = checked_key if checked_key is not None else tts_api_key(cfg, p, m, **({"observe_key": observe_key} if observe_key is not None else {}))
    env = {"OMNI_TTS_API_PROVIDER": adapter, "OMNI_TTS_API_MODEL": m.model_id,
           "OMNI_TTS_API_VOICE": default_voice, "OMNI_TTS_API_KEY": key}
    host = urlsplit(p.base_url).hostname
    if adapter == "vllm":
        env["OMNI_TTS_API_BASE_URL"] = p.base_url
    elif platforms := voice_profile(adapter, m.model_id).get("platforms"):
        env["OMNI_TTS_API_ENDPOINT"] = audio_endpoint(p.base_url, platforms)
    elif p.preset_id == "qwen":
        endpoint = urlsplit(provider_catalog()[adapter]["endpoint"])
        env["OMNI_TTS_API_ENDPOINT"] = "wss://" + host + endpoint.path
    elif adapter == "minimax":
        env["OMNI_TTS_API_ENDPOINT"] = "wss://" + host + "/ws/v1/t2a_v2"
    elif adapter == "xfyun_clone":
        # Store all three Xfyun credentials in the encrypted model/provider key.
        credentials = xfyun_credentials(key)
        env.update({"OMNI_TTS_API_APP_ID": credentials["app_id"], "OMNI_TTS_API_KEY": credentials["key"],
                    "OMNI_TTS_API_SECRET": credentials["secret"]})
    elif adapter == "volcengine_seed3" and key.lstrip().startswith("{"):
        raise ValueError("Seed TTS 3.0 requires API Key authentication")
    elif adapter == "volcengine" and key.lstrip().startswith("{"):
        credentials = credential_fields(key, {"app_id", "key"})
        env.update({"OMNI_TTS_API_APP_ID": credentials["app_id"], "OMNI_TTS_API_KEY": credentials["key"]})
    return env


def managed_tts_config(db, cfg, descriptor, *, timings=None, compact=False, requested_voice=None, observe_validation=None):
    if (not isinstance(descriptor, dict) or set(descriptor) != {"route", "connection_ref", "model_id"}
            or not all(isinstance(v, str) for v in descriptor.values())
            or not ROUTE.fullmatch(descriptor["route"]) or not descriptor["connection_ref"].startswith(REF)):
        return None
    if compact:
        if requested_voice is not None and (not isinstance(requested_voice, str) or not 1 <= len(requested_voice) <= 1000):
            return None
        return compact_tts_config(db, cfg, descriptor, requested_voice, timings, observe_validation)
    started = monotonic()
    selected = next(_available_tts_candidates(db, cfg, descriptor["connection_ref"][len(REF):]), None)
    if timings is not None:
        timings["resolver_available_ms"] = round((monotonic() - started) * 1000)
    if selected is None:
        return None
    m, p = selected.model, selected.provider
    binding = binding_for(cfg, m, p)
    if (binding.worker_route, binding.model_id) != (descriptor["route"], descriptor["model_id"]):
        return None
    started = monotonic()
    # Runtime needs only the same authorized directory's IDs and default.
    # UI-only choice/parameter enumeration remains unchanged in choice();
    # settings_from_config and the Worker still validate the actual voice/schema.
    voices = [voice.id for voice in selected.voices]
    if timings is not None:
        timings["resolver_choice_ms"] = round((monotonic() - started) * 1000)
    started = monotonic()
    try:
        env = _upstream_env(cfg, m, p, selected.adapter, selected.default_voice,
                            checked_key=selected.checked_key)
        settings_from_config(env)
    except (ValueError, CredentialError, TypeError):
        return None
    # Under READ COMMITTED, the directory may have changed during resolution.
    # Fresh version/enable/issuer checks reject revisions before returning;
    # no claim of atomic revocation of an operation already in flight.
    if not binding_is_current(db, cfg, binding, "tts"):
        return None
    result = {"env": env, "voices": voices}
    if timings is not None:
        timings["resolver_config_ms"] = round((monotonic() - started) * 1000)
    return result


def compact_tts_config(db, cfg, descriptor, requested_voice, timings, observe_validation=None):
    started = monotonic()
    rows = next(_tts_rows(db, cfg, descriptor["connection_ref"][len(REF):]), None)
    if rows is None:
        return None
    m, p = rows
    binding = binding_for(cfg, m, p)
    if (binding.worker_route, binding.model_id) != (descriptor["route"], descriptor["model_id"]):
        return None
    adapter = adapter_for(p.preset_id, m.model_id)
    if not adapter or not configured(p, m):
        return None
    if timings is not None:
        timings["resolver_available_ms"] = round((monotonic() - started) * 1000)
    started = monotonic()
    default, chosen = voice_selection(db, m, p, adapter, requested_voice)
    if not default or not chosen:
        return None
    if timings is not None:
        timings["resolver_choice_ms"] = round((monotonic() - started) * 1000)
    started = monotonic()
    keys = []
    options = {"observe_key": keys.append} if observe_validation is not None else {}
    try:
        # Preserve the original default's parameter baseline; the Worker
        # validates overrides against the independently confirmed chosen voice.
        env = _upstream_env(cfg, m, p, adapter, default, **options)
        if adapter == "volcengine_seed3" and not env["OMNI_TTS_API_KEY"]:
            return None
        settings_from_config(env)
    except (ValueError, CredentialError, TypeError):
        return None
    if not binding_is_current(db, cfg, binding, "tts"):
        return None
    if timings is not None:
        timings["resolver_config_ms"] = round((monotonic() - started) * 1000)
    if observe_validation is not None:
        observe_validation(binding, RouteValidation(validation_digest(m, p), keys[0] if keys else None))
    return {"env": env, "voice": chosen}
