"""Admin routes for an individual Provider TTS model's voice directory."""
import asyncio
from io import BytesIO
import wave

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .access import lock_access
from .models import Application, ProviderVoice, User
from .provider_credentials import CredentialError
from .tts_catalog import VoiceView, XfyunCredentialError, adapter_for, choice, upstream_env, voice_directory

import httpx
from omniduplex_native.api_tts import ADAPTERS, ResponseTTS, TTSError, settings_from_config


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

    def target(db, actor, provider_id, model_id):
        p = owned(db, actor, provider_id)
        m = owned_model(db, p, model_id)
        adapter = adapter_for(p.preset_id, m.model_id)
        if not adapter or m.kind != "tts":
            raise HTTPException(404, "unknown_tts_model")
        return p, m, adapter

    def directory(db, m, adapter):
        voices, _ = voice_directory(db, m, adapter)
        for configured in db.scalars(select(Application.tts_parameters).where(Application.tts_model_id == m.id)):
            for voice in voices:
                if voice.id == configured.get("voice") or ("voice" not in configured and voice.default):
                    voice.references += 1
                    break
        return voices

    @api.get(root)
    def list_voices(provider_id: str, model_id: str, actor: User = Depends(admin),
                    db: Session = Depends(database)) -> list[VoiceView]:
        _, m, adapter = target(db, actor, provider_id, model_id)
        return directory(db, m, adapter)

    @api.post(root)
    def add_voices(provider_id: str, model_id: str, value: VoiceImport, actor: User = Depends(admin),
                   db: Session = Depends(database)) -> list[VoiceView]:
        lock_access(db)
        _, m, adapter = target(db, actor, provider_id, model_id)
        existing = {voice.id for voice in directory(db, m, adapter)}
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
        return directory(db, m, adapter)

    @api.post(root + "/delete")
    def remove_voices(provider_id: str, model_id: str, value: VoiceDelete, actor: User = Depends(admin),
                      db: Session = Depends(database)) -> list[VoiceView]:
        lock_access(db)
        _, m, adapter = target(db, actor, provider_id, model_id)
        by_id = {voice.id: voice for voice in directory(db, m, adapter)}
        if any(vid not in by_id for vid in value.ids):
            raise HTTPException(409, "unknown_voice")
        if any(by_id[vid].references or by_id[vid].default for vid in value.ids):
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
        return directory(db, m, adapter)

    @api.post(root + "/preview", response_class=Response, responses={
        200: {"content": {"audio/wav": {"schema": {"type": "string", "format": "binary"}}}},
    })
    async def preview_voice(provider_id: str, model_id: str, value: VoicePreview,
                            actor: User = Depends(admin), db: Session = Depends(database)):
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
