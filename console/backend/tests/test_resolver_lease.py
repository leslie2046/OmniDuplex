"""Actual private HTTP authority + SQL rows; no real provider requests."""
from concurrent.futures import ThreadPoolExecutor
import base64
import json
from statistics import median
from time import perf_counter
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app import api_binding, asr_binding, tts_catalog, resolver_validation as validation, provider_credentials
from app.api_llm_resolver import resolver_router
from app.models import ModelProvider, ProviderModel, ProviderVoice
from app.provider_credentials import encrypt
from omniduplex_native.api_resolver_cache_policy import TTL_ENV, TTL_HEADER
from omniduplex_native.tts_route_parameters import TTS_COMPACT_HEADER, compact_voice_header
from tests.test_resolver_request_dedup import (add, asr_descriptor, describe, resolver_store,
                                              tts_descriptor, SEED3, STREAM_ASR)
from tests.test_gateway_light_authorization import monitor_store


@pytest.fixture(params=["llm", "batch", "stream", "tts"])
def authority(request, monitor_store, monkeypatch):
    monkeypatch.delenv(TTL_ENV,raising=False)
    engine, config = monitor_store
    cfg = config()
    mode = request.param
    kind = "asr" if mode in ("batch","stream") else mode
    module = {"llm":api_binding, "asr":asr_binding, "tts":tts_catalog}[kind]
    preset = "volcengine" if mode in ("tts","stream") else "vllm"
    base = "https://openspeech.bytedance.com" if preset == "volcengine" else "http://fixture/v1"
    mid,pid = add(engine,cfg,preset,base,SEED3 if mode=="tts" else STREAM_ASR if mode=="stream" else "fixture",
                  kind=kind,directory_size=3050 if mode=="tts" else 0)
    def descriptor():
        if kind=="tts": return tts_descriptor(engine,cfg,mid)
        if kind=="asr": return asr_descriptor(engine,cfg,mid,mode=="stream")
        with Session(engine) as db: return describe(next(api_binding.available(db,cfg,mid)))
    lookup = {"tts":tts_catalog.managed_tts_config,"asr":asr_binding.managed_asr_config,
              "llm":api_binding.managed_route_config}[kind]
    app = FastAPI()
    app.include_router(resolver_router(cfg,engine,path="/resolve",lookup_config=lookup,
                                       token="synthetic",tts_timing=kind=="tts",kind=kind))
    headers = {"Authorization":"Bearer synthetic",validation.CACHE_HEADER:"1"}
    if kind=="tts": headers[TTS_COMPACT_HEADER] = compact_voice_header("fixture-manual")
    with TestClient(app) as client:
        yield engine,cfg,mode,module,mid,pid,descriptor,client,headers


def get_proof(client, desc, headers):
    response=client.post("/resolve",json=desc,headers=headers)
    assert response.status_code==200,response.status_code
    assert response.headers[validation.PROOF_HEADER]
    assert response.headers["Cache-Control"]=="no-store"
    return response


def test_hit_reads_one_authoritative_query_no_decrypt(authority):
    engine,cfg,mode,module,mid,pid,descriptor,client,headers = authority
    desc=descriptor()
    full=get_proof(client,desc,headers)
    checked={**headers,validation.PROOF_HEADER:full.headers[validation.PROOF_HEADER]}
    reads=[]
    def capture(conn,cursor,sql,params,context,executemany):
        if sql.lstrip().lower().startswith("select"): reads.append(sql.lower())
    event.listen(engine,"before_cursor_execute",capture)
    try:
        with patch.object(module,"decrypt",side_effect=AssertionError("decrypt on hit")), \
             patch.object(tts_catalog,"voice_directory",side_effect=AssertionError("directory rebuilt")), \
             patch.object(tts_catalog,"voice_selection",side_effect=AssertionError("membership rebuilt")):
            for _ in range(3):
                before=len(reads)
                hit=client.post("/resolve",json=desc,headers=checked)
                assert hit.status_code==204 and hit.content==b""
                assert hit.headers[validation.VALIDATED_HEADER]=="1"
                for phase in ("Queue", "Lookup", "Input", "Return", "Handler"):
                    assert hit.headers["X-OD-Resolver-"+phase+"-Ms"].isdigit()
                assert len(reads)==before+1
        assert not any("tts_voice_snapshot" in sql or "provider_voices" in sql for sql in reads)
    finally:
        event.remove(engine,"before_cursor_execute",capture)
    # Old clients still get complete fresh replies; proof is never emitted by default.
    legacy=client.post("/resolve",json=desc,headers={"Authorization":"Bearer synthetic"})
    assert legacy.status_code==200 and validation.PROOF_HEADER not in legacy.headers


@pytest.mark.parametrize("change",["model_version","provider_version","disabled","issuer","key_file","bad_proof","foreign_descriptor"])
def test_revoke_proof_fails_closed(authority,change):
    engine,cfg,mode,module,mid,pid,descriptor,client,headers = authority
    desc=descriptor()
    proof=get_proof(client,desc,headers).headers[validation.PROOF_HEADER]
    if change in ("model_version","provider_version","disabled","issuer"):
        with Session(engine) as db,db.begin():
            m,p=db.get(ProviderModel,mid),db.get(ModelProvider,pid)
            if change=="model_version": m.version+=1
            elif change=="provider_version": p.version+=1
            elif change=="disabled": m.enabled=False
            else: p.issuer="foreign"
    elif change=="key_file":
        provider_credentials._path(cfg.provider_key_dir,cfg.oidc_issuer).unlink()
    elif change=="bad_proof":
        proof=proof[:-1]+("0" if proof[-1]!="0" else "1")
    elif change=="foreign_descriptor":
        desc={**desc,"model_id":"foreign"}
    denied=client.post("/resolve",json=desc,headers={**headers,validation.PROOF_HEADER:proof})
    assert denied.status_code==409 and not denied.content
    assert validation.VALIDATED_HEADER not in denied.headers
    assert validation.PROOF_HEADER not in denied.headers


def test_credential_rotation_new_route_and_late_proof(authority):
    engine,cfg,mode,module,mid,pid,descriptor,client,headers=authority
    old=descriptor()
    old_proof=get_proof(client,old,headers).headers[validation.PROOF_HEADER]
    # Multiple independent callers (e.g. workers) must each check authority.
    def check(_):
        return client.post("/resolve",json=old,headers={**headers,validation.PROOF_HEADER:old_proof}).status_code
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(check,range(8)))==[204]*8
        with Session(engine) as db,db.begin():
            p=db.get(ModelProvider,pid)
            p.credential_ciphertext=encrypt(cfg.provider_key_dir,p.issuer,p.id,"new-synthetic-key")
            p.version+=1
        assert list(pool.map(check,range(8)))==[409]*8
    current=descriptor()
    fresh=get_proof(client,current,headers)
    assert "new-synthetic-key" in fresh.text
    assert client.post("/resolve",json=current,headers={**headers,validation.PROOF_HEADER:fresh.headers[validation.PROOF_HEADER]}).status_code==204


def test_key_fingerprint_change_and_expiry_refresh(authority,monkeypatch):
    engine,cfg,mode,module,mid,pid,descriptor,client,headers=authority
    desc=descriptor()
    monkeypatch.setattr(validation,"time",lambda:1000)
    full=get_proof(client,desc,headers)
    old=full.headers[validation.PROOF_HEADER]
    assert full.headers[TTL_HEADER]=="600"
    path=provider_credentials._path(cfg.provider_key_dir,cfg.oidc_issuer)
    path.write_bytes(path.read_bytes()+b"\n")
    fresh=get_proof(client,desc,{**headers,validation.PROOF_HEADER:old})
    assert fresh.json()["config"]==full.json()["config"]
    changed=fresh.headers[validation.PROOF_HEADER]
    assert changed!=old
    assert client.post("/resolve",json=desc,headers={**headers,validation.PROOF_HEADER:changed}).status_code==204
    monkeypatch.setattr(validation,"time",lambda:1599)
    assert client.post("/resolve",json=desc,headers={**headers,validation.PROOF_HEADER:changed}).status_code==204
    monkeypatch.setattr(validation,"time",lambda:1600)
    fresh=get_proof(client,desc,{**headers,validation.PROOF_HEADER:changed})
    assert fresh.headers[validation.PROOF_HEADER]!=changed


def test_tts_voice_proof_is_specific_and_revoked(authority):
    engine,cfg,mode,module,mid,pid,descriptor,client,headers=authority
    if mode!="tts": return
    desc=descriptor()
    full=get_proof(client,desc,headers)
    proof=full.headers[validation.PROOF_HEADER]
    assert client.post("/resolve",json=desc,headers={**headers,TTS_COMPACT_HEADER:compact_voice_header(None),
                                                    validation.PROOF_HEADER:proof}).status_code==409
    with Session(engine) as db,db.begin():
        db.get(ProviderVoice,(mid,"fixture-manual")).hidden=True
        db.get(ProviderModel,mid).version+=1
    assert client.post("/resolve",json=desc,headers={**headers,validation.PROOF_HEADER:proof}).status_code==409


def test_synthetic_authorization_timing(authority):
    engine,cfg,mode,module,mid,pid,descriptor,client,headers=authority
    desc=descriptor()
    full,light=[],[]
    for _ in range(5):
        start=perf_counter()
        result=get_proof(client,desc,headers)
        full.append((perf_counter()-start)*1000)
        start=perf_counter()
        reply=client.post("/resolve",json=desc,headers={**headers,validation.PROOF_HEADER:result.headers[validation.PROOF_HEADER]})
        assert reply.status_code==204 and not reply.content
        light.append((perf_counter()-start)*1000)
    print("synthetic",mode,"full/validation_ms",round(median(full),2),round(median(light),2),
          "body_bytes",len(result.content),len(reply.content))


def test_changed_deployment_policy_requires_full_resolution(authority,monkeypatch):
    engine,cfg,mode,module,mid,pid,descriptor,client,headers=authority
    desc=descriptor()
    full=get_proof(client,desc,headers)
    proof=full.headers[validation.PROOF_HEADER]
    monkeypatch.setattr(validation,"policy_revision",lambda:"f"*64)
    refreshed=get_proof(client,desc,{**headers,validation.PROOF_HEADER:proof})
    assert refreshed.json()["config"]==full.json()["config"]
    assert refreshed.headers[validation.PROOF_HEADER]!=proof
    assert client.post("/resolve",json=desc,headers={**headers,validation.PROOF_HEADER:refreshed.headers[validation.PROOF_HEADER]}).status_code==204


def test_ttl_mismatch_old_proof_and_disable(authority,monkeypatch):
    engine,cfg,mode,module,mid,pid,descriptor,client,headers=authority
    desc=descriptor()
    kind="asr" if mode in ("batch","stream") else mode
    monkeypatch.setattr(validation,"time",lambda:1000)
    original=get_proof(client,desc,headers)
    proof=original.headers[validation.PROOF_HEADER]
    encoded=proof.split(".")[0].encode()
    claims=json.loads(base64.urlsafe_b64decode(encoded+b"="*(-len(encoded)%4)))
    assert claims["iat"]==1000 and claims["exp"]==1600
    # A previously deployed 60-second implementation had no issuance
    # claim. It must refresh rather than extend the old proof.
    legacy={k:v for k,v in claims.items() if k!="iat"}
    raw=base64.urlsafe_b64encode(validation._canonical(legacy)).rstrip(b"=")
    old=raw.decode()+"."+validation._signature(cfg,raw)
    assert get_proof(client,desc,{**headers,validation.PROOF_HEADER:old}).headers[TTL_HEADER]=="600"
    with Session(engine) as db:
        assert validation.validate(db,cfg,kind,desc,mode=="tts",
                                   "fixture-manual" if mode=="tts" else None,proof,ttl=120)=="refresh"
    monkeypatch.setenv(TTL_ENV,"120")
    app=FastAPI()
    lookup={"tts":tts_catalog.managed_tts_config,"asr":asr_binding.managed_asr_config,
            "llm":api_binding.managed_route_config}[kind]
    app.include_router(resolver_router(cfg,engine,path="/resolve",lookup_config=lookup,
                                      token="synthetic",tts_timing=mode=="tts",kind=kind))
    with TestClient(app) as shorter:
        fresh=get_proof(shorter,desc,{**headers,validation.PROOF_HEADER:proof})
        assert fresh.headers[TTL_HEADER]=="120"
        new=fresh.headers[validation.PROOF_HEADER]
        assert shorter.post("/resolve",json=desc,headers={**headers,validation.PROOF_HEADER:new}).status_code==204
        # TTL is not a revocation grace period.
        with Session(engine) as db,db.begin():
            db.get(ProviderModel,mid).enabled=False
        assert shorter.post("/resolve",json=desc,headers={**headers,validation.PROOF_HEADER:new}).status_code==409
        with Session(engine) as db,db.begin():
            db.get(ProviderModel,mid).enabled=True
    monkeypatch.setenv(TTL_ENV,"0")
    disabled=FastAPI()
    disabled.include_router(resolver_router(cfg,engine,path="/resolve",lookup_config=lookup,
                                           token="synthetic",tts_timing=mode=="tts",kind=kind))
    with TestClient(disabled) as no_cache:
        fresh=no_cache.post("/resolve",json=desc,headers={**headers,validation.PROOF_HEADER:proof})
        assert fresh.status_code==200
        assert validation.PROOF_HEADER not in fresh.headers and TTL_HEADER not in fresh.headers
    monkeypatch.setenv(TTL_ENV,"-1")
    with pytest.raises(ValueError,match=TTL_ENV):
        resolver_router(cfg,engine,path="/resolve",lookup_config=lookup,token="synthetic",
                        tts_timing=mode=="tts",kind=kind)
