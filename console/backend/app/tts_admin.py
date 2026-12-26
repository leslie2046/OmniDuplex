"""Admin routes for an individual Provider TTS model's voice directory."""
import asyncio
import logging
import json
from io import BytesIO
from time import monotonic
import wave

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .access import lock_access
from .models import Application, ProviderVoice, User
from .provider_credentials import CredentialError, decrypt
from .provider_presets import configured
from .tts_catalog import (voice_catalog_capabilities, VoiceView, XfyunCredentialError, adapter_for, choice, tts_api_key,
                          upstream_env, voice_directory, voice_sync_scope)
from .tts_voice_sync import MiniMaxSyncDiagnostic, fetch_voices
from .volcengine_voice_catalog import (CatalogResponseError, list_clone_candidates, query_clone, list_system_voices, openapi_request, SEED3_MODEL, ICL2_MODEL)

import httpx
from httpx import HTTPStatusError
from omniduplex_native.api_tts import ADAPTERS, ResponseTTS, TTSError, settings_from_config


log = logging.getLogger(__name__)


class VoiceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    id: str = Field(min_length=1, max_length=128)

    @field_validator("id")
    @classmethod
    def printable(cls, value):
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("Invalid voice ID")
        return value


class VoiceImport(BaseModel):
    voices: list[VoiceInput] = Field(min_length=1, max_length=500)


class VoiceDelete(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)


class VoicePreview(BaseModel):
    voice: str = Field(min_length=1, max_length=128)


def mount_voice_routes(api, cfg, database, admin, owned, owned_model, commit):
    root = "/{provider_id}/models/{model_id}/voices"
    preview_capacity = asyncio.Semaphore(4)
    refresh_capacity = asyncio.Semaphore(4)

    def target(db, actor, provider_id, model_id):
        p = owned(db, actor, provider_id)
        m = owned_model(db, p, model_id)
        adapter = adapter_for(p.preset_id, m.model_id)
        if not adapter or m.kind != "tts":
            raise HTTPException(404, "unknown_tts_model")
        return p, m, adapter

    def directory(db, m, p, adapter):
        voices, _ = voice_directory(db, m, p, adapter)
        for configured in db.scalars(select(Application.tts_parameters).where(Application.tts_model_id == m.id)):
            for voice in voices:
                if voice.id == configured.get("voice") or ("voice" not in configured and voice.default):
                    voice.references += 1
                    break
        return voices

    @api.get(root)
    def list_voices(provider_id: str, model_id: str, actor: User = Depends(admin),
                    db: Session = Depends(database)) -> list[VoiceView]:
        p, m, adapter = target(db, actor, provider_id, model_id)
        return directory(db, m, p, adapter)

    def prepare_refresh(db, actor, provider_id, model_id, started):
        p, m, adapter = target(db, actor, provider_id, model_id)
        capabilities = voice_catalog_capabilities(p.preset_id, m.model_id)
        if not capabilities["voice_sync"]:
            raise HTTPException(404, "voice_sync_unsupported")
        if not configured(p, m):
            if p.preset_id == "minimax":
                MiniMaxSyncDiagnostic(phase="configuration", reason="not_configured").report(started)
            raise HTTPException(409, "voice_sync_unconfigured")
        try:
            key = tts_api_key(cfg, p, m)
        except CredentialError:
            if p.preset_id == "minimax":
                MiniMaxSyncDiagnostic(phase="configuration", reason="credential_unavailable").report(started)
            raise HTTPException(409, "voice_sync_unconfigured") from None
        if adapter == "volcengine_seed3" and (not key or key.lstrip().startswith("{")):
            raise HTTPException(409, "voice_sync_unconfigured")
        catalog_credential = None
        if capabilities["voice_catalog_credentials"] == "ak_sk_project":
            if not p.voice_catalog_ciphertext:
                raise HTTPException(409, "voice_catalog_unconfigured")
            try:
                catalog_credential = json.loads(decrypt(cfg.provider_key_dir, p.issuer, "voice-catalog:" + p.id,
                                                       p.voice_catalog_ciphertext))
                if set(catalog_credential) != {"ak", "sk", "project"} or not all(
                        isinstance(x, str) and x.strip() for x in catalog_credential.values()):
                    raise ValueError()
            except (CredentialError, ValueError, TypeError):
                raise HTTPException(409, "voice_catalog_unconfigured") from None
        values = (p.preset_id, p.base_url, key, m.model_id)
        scope = voice_sync_scope(p, m)
        original_snapshot = m.tts_voice_snapshot
        db.rollback()
        return values, scope, original_snapshot, catalog_credential

    def store_refresh(db, actor, provider_id, model_id, scope, original_snapshot, voices):
        lock_access(db)
        p, m, adapter = target(db, actor, provider_id, model_id)
        if voice_sync_scope(p, m) != scope:
            raise HTTPException(409, "voice_sync_connection_changed")
        before = directory(db, m, p, adapter)
        if m.tts_voice_snapshot != original_snapshot:
            return before
        previous_default = next((voice.id for voice in before if voice.default), None)
        snapshot = {"scope": scope, "voices": [voice.model_dump() for voice in voices],
                    "default": previous_default}
        old_snapshot = m.tts_voice_snapshot
        m.tts_voice_snapshot = snapshot
        after = directory(db, m, p, adapter)
        after_ids = {voice.id for voice in after}
        for voice in before:
            if voice.references and voice.id not in after_ids:
                db.add(ProviderVoice(model_id=m.id, voice_id=voice.id, name=voice.name))
        refreshed = directory(db, m, p, adapter)
        default = next((voice.id for voice in refreshed if voice.default), None)
        m.tts_voice_snapshot = {**snapshot, "default": default}
        if old_snapshot != m.tts_voice_snapshot:
            m.version += 1
            commit(db, actor, "provider.voices.refresh", m.id)
        return refreshed

    @api.post(root + "/refresh")
    async def refresh_voices(provider_id: str, model_id: str, actor: User = Depends(admin),
                             db: Session = Depends(database)) -> list[VoiceView]:
        started = monotonic()
        values, scope, original_snapshot, catalog_credential = await run_in_threadpool(prepare_refresh, db, actor, provider_id, model_id, started)
        diagnostic = MiniMaxSyncDiagnostic() if values[0] == "minimax" else None
        phase = "catalog"
        try:
            async with asyncio.timeout(60 if values[0] == "volcengine" else 20), refresh_capacity:
                if values[0] != "volcengine":
                    voices = await fetch_voices(*values, diagnostic=diagnostic)
                else:
                    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                        async def request(url, body):
                            return await openapi_request(client, catalog_credential, url, body)
                        voices = []
                        if values[3] == SEED3_MODEL:
                            phase = "system_catalog"
                            voices = await list_system_voices(request)
                            if not voices:
                                # Only a fully validated catalog with no 3.0
                                # matches reaches this branch. Keep known
                                # previous system rows for this exact scope,
                                # or use bundled presets; still refresh clones.
                                if original_snapshot and original_snapshot.get("scope") == scope:
                                    voices = [VoiceView.model_validate(row) for row in original_snapshot["voices"]
                                              if row.get("source") == "system"]
                                log.info("volcengine_voice_system_coverage fallback=%s",
                                         "previous_snapshot" if voices else "bundled_presets")
                        phase = "clone_catalog"
                        candidates = await list_clone_candidates(request, catalog_credential["project"], values[3])
                        phase = "voice_status"
                        # Bound concurrent requests without a task per directory entry.
                        entries = list(candidates.items())
                        for offset in range(0, len(entries), 8):
                            checked = await asyncio.gather(*(query_clone(client, values[2], vid, name, model=values[3])
                                                           for vid, name in entries[offset:offset+8]))
                            voices.extend(voice for voice in checked if voice is not None)
                        if len({v.id for v in voices}) != len(voices):
                            raise ValueError("Conflicting voice catalog IDs")
        except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError, TimeoutError) as exc:
            if diagnostic:
                diagnostic.report(started, exc)
            if values[0] == "volcengine":
                status = exc.response.status_code if isinstance(exc, HTTPStatusError) else "-"
                reason = "http_status" if isinstance(exc, HTTPStatusError) else "timeout" if isinstance(exc, TimeoutError) else (
                    "transport" if isinstance(exc, httpx.HTTPError) else "invalid_response")
                detail = str(exc) if isinstance(exc, CatalogResponseError) else "-"
                log.warning("volcengine_voice_sync_failed phase=%s reason=%s upstream_http_status=%s detail=%s elapsed_ms=%d",
                            phase, reason, status, detail, (monotonic() - started) * 1000)
            raise HTTPException(502, "voice_sync_failed") from None
        return await run_in_threadpool(store_refresh, db, actor, provider_id, model_id, scope, original_snapshot, voices)

    def store_added_voices(provider_id: str, model_id: str, value: VoiceImport, actor: User = Depends(admin),
                   db: Session = Depends(database), verified_scope=None) -> list[VoiceView]:
        lock_access(db)
        p, m, adapter = target(db, actor, provider_id, model_id)
        if adapter == "volcengine_seed3" and verified_scope != voice_sync_scope(p, m):
            raise HTTPException(409, "voice_sync_connection_changed")
        existing = {voice.id for voice in directory(db, m, p, adapter)}
        ids = {voice.id for voice in value.voices}
        if len(ids) != len(value.voices) or ids & existing:
            raise HTTPException(409, "duplicate_voice_id")
        if len(existing) + len(ids) > 2000:
            raise HTTPException(409, "voice_directory_limit")
        for voice in value.voices:
            row = db.get(ProviderVoice, (m.id, voice.id))
            if row is None:
                db.add(ProviderVoice(model_id=m.id, voice_id=voice.id, name=voice.name))
            else:
                row.name, row.hidden = voice.name, False
        m.version += 1
        commit(db, actor, "provider.voices.add", m.id)
        return directory(db, m, p, adapter)

    def prepare_add(db, actor, provider_id, model_id):
        p, m, adapter = target(db, actor, provider_id, model_id)
        if adapter != "volcengine_seed3":
            db.rollback()
            return None, None, None
        if not configured(p, m):
            raise HTTPException(409, "voice_sync_unconfigured")
        try:
            key = tts_api_key(cfg, p, m)
        except CredentialError:
            raise HTTPException(409, "voice_sync_unconfigured") from None
        if not key or (adapter == "volcengine_seed3" and key.lstrip().startswith("{")):
            raise HTTPException(409, "voice_sync_unconfigured")
        scope = voice_sync_scope(p, m)
        model = m.model_id
        db.rollback()
        return key, scope, model

    @api.post(root)
    async def add_voices(provider_id: str, model_id: str, value: VoiceImport, actor: User = Depends(admin),
                         db: Session = Depends(database)) -> list[VoiceView]:
        key, scope, model = await run_in_threadpool(prepare_add, db, actor, provider_id, model_id)
        if key is not None:
            try:
                async with asyncio.timeout(60), refresh_capacity, httpx.AsyncClient(timeout=10, trust_env=False) as client:
                    for i in range(0, len(value.voices), 8):
                        checked = await asyncio.gather(*(query_clone(client, key, v.id, v.name, model=model)
                                                       for v in value.voices[i:i+8]))
                        if any(voice is None for voice in checked):
                            raise HTTPException(422, "unsupported_voice")
            except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError, TimeoutError):
                raise HTTPException(502, "voice_sync_failed") from None
        return await run_in_threadpool(store_added_voices, provider_id, model_id, value, actor, db, scope)

    @api.post(root + "/delete")
    def remove_voices(provider_id: str, model_id: str, value: VoiceDelete, actor: User = Depends(admin),
                      db: Session = Depends(database)) -> list[VoiceView]:
        lock_access(db)
        p, m, adapter = target(db, actor, provider_id, model_id)
        by_id = {voice.id: voice for voice in directory(db, m, p, adapter)}
        if any(vid not in by_id for vid in value.ids):
            raise HTTPException(409, "unknown_voice")
        if any(by_id[vid].references or by_id[vid].default or by_id[vid].source for vid in value.ids):
            raise HTTPException(409, "voice_in_use")
        for vid in set(value.ids):
            voice = by_id[vid]
            row = db.get(ProviderVoice, (m.id, vid))
            if not voice.preset:
                db.delete(row)
            elif row is not None:
                row.hidden = True
            else:
                db.add(ProviderVoice(model_id=m.id, voice_id=vid, name=voice.name, hidden=True))
        m.version += 1
        commit(db, actor, "provider.voices.delete", m.id)
        return directory(db, m, p, adapter)

    def prepare_preview(db, actor, provider_id, model_id, value):
        p, m, adapter = target(db, actor, provider_id, model_id)
        selected = choice(db, m, p)
        if not p.enabled or not m.enabled or value.voice not in {voice.id for voice in selected.voices}:
            raise HTTPException(409, "voice_unavailable")
        try:
            env = upstream_env(cfg, m, p, selected)
            env["OMNI_TTS_API_VOICE"] = value.voice
            profile, voice, language, instructions, _, _ = settings_from_config(env)
        except XfyunCredentialError:
            raise HTTPException(409, "invalid_xfyun_credentials") from None
        except (CredentialError, ValueError, TypeError, KeyError):
            raise HTTPException(409, "tts_preview_unavailable") from None
        db.rollback()  # Release the directory row locks before the upstream call.
        return adapter, env, profile, voice, language, instructions

    @api.post(root + "/preview", response_class=Response, responses={
        200: {"content": {"audio/wav": {"schema": {"type": "string", "format": "binary"}}}},
    })
    async def preview_voice(provider_id: str, model_id: str, value: VoicePreview,
                            actor: User = Depends(admin), db: Session = Depends(database)):
        adapter, env, profile, voice, language, instructions = await run_in_threadpool(
            prepare_preview, db, actor, provider_id, model_id, value)
        pcm = bytearray()

        async def audio(chunk):
            if len(pcm) + len(chunk) > 480_000:
                raise TTSError("Preview audio too long")
            pcm.extend(chunk)

        async def metric(*_, **__):
            pass

        try:
            async with asyncio.timeout(15), preview_capacity, httpx.AsyncClient(timeout=12, trust_env=False) as client:
                pool = {}
                response = ResponseTTS(ADAPTERS[adapter](profile, voice, language, instructions, pool, env=env, http=client))
                response.start(audio=audio, metric=metric)
                try:
                    await response.append_text("你好，这是语音合成的试听音频。")
                    await response.send_eof()
                    await response.worker
                finally:
                    await response.cancel()
                    await asyncio.gather(*(socket.close() for socket in pool.values()), return_exceptions=True)
        except (TTSError, TimeoutError):
            raise HTTPException(502, "tts_preview_failed") from None
        buf = BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
        return Response(buf.getvalue(), media_type="audio/wav", headers={"Cache-Control":"no-store"})
