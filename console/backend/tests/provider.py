"""Loopback-only identity and model catalog fixtures. Never deploy this app."""
import base64
import hashlib
import secrets
import time
from urllib.parse import parse_qs, urlencode

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse

issuer = "http://127.0.0.1:8146"
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
app = FastAPI()
codes = {}


def signed(sub, nonce, **override):
    now = int(time.time())
    claims = dict(iss=issuer, sub=sub, aud="test", name="林舟" if sub == "owner" else "周瑶",
                  nonce=nonce, exp=now+120, iat=now, email="shared@example.org")
    claims.update(override)
    return jwt.encode(claims, key, "RS256", headers={"kid": "fixture"})


@app.get("/.well-known/openid-configuration")
def discovery():
    return dict(issuer=issuer, authorization_endpoint=issuer+"/authorize", token_endpoint=issuer+"/token",
                jwks_uri=issuer+"/keys", id_token_signing_alg_values_supported=["RS256"])


@app.get("/keys")
def keys():
    public = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    return {"keys": [dict(public, kid="fixture", alg="RS256", use="sig")]}


@app.get("/authorize")
def authorize(request: Request):
    p = request.query_params
    if p["redirect_uri"] != "http://127.0.0.1:5173/auth/callback" or p["code_challenge_method"] != "S256":
        raise HTTPException(400)
    code = secrets.token_urlsafe(32)
    codes[code] = (request.cookies.get("fixture", "member"), p["nonce"], p["code_challenge"])
    return RedirectResponse(p["redirect_uri"] + "?" + urlencode({"code": code, "state": p["state"]}))


@app.post("/token")
async def token(request: Request):
    fields = parse_qs((await request.body()).decode())
    sub, nonce, challenge = codes.pop(fields["code"][0])
    verify(challenge, fields)
    return tokens(signed(sub, nonce, nickname={"owner": "linzhou", "member": "zhouyao"}.get(sub, "fixture_user")))


def verify(challenge, fields):
    value = hashlib.sha256(fields["code_verifier"][0].encode()).digest()
    assert base64.urlsafe_b64encode(value).decode().rstrip("=") == challenge


def tokens(id_token):
    return dict(access_token="test-only", token_type="Bearer", id_token=id_token)


@app.get("/v1/models")
def model_catalog(request: Request):
    # Real HTTP metadata, not an external vendor account or a patched Console.
    if request.headers.get("authorization") != "Bearer fixture-browser-provider-key":
        raise HTTPException(401)
    return {"data": [
        {"id": "fixture-language", "model_type": "LLM", "model_ability": ["chat"]},
        {"id": "fixture-recognition", "model_type": "audio", "model_ability": ["audio2text"]},
        {"id": "fixture-synthesis", "model_type": "audio", "model_ability": ["text2audio"]},
        {"id": "fixture-embedding", "model_type": "embedding"},
        {"id": "fixture-unknown"},
    ]}
