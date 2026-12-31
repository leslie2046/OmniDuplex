"""Signed, bounded ASR-only diagnostics over the production Worker UDS.

No LLM/Judge/TTS request is created. Audio and reference text are transient.
Expose only on a deployment-owned Head, never through public Gateway routing.
"""
import asyncio
from array import array
import base64
import hashlib
import hmac
import json
import sys
import time
import unicodedata

from omniduplex_native.api_asr import ApiASRError
from omniduplex_native.api_asr_routes import asr_descriptor
from omniduplex_native.api_routes import signing_key, verify
from omniduplex_native.api_asr_worker import recognize, RemoteASRStream
from omniduplex_native.asr_model_profiles import streaming_model
from omniduplex_native.api_asr_protocol import FRAME_BYTES

PATH = "/internal/omniduplex/api-asr/probe"
PROOF_HEADER = "x-omniduplex-asr-proof"
SIGNATURE_HEADER = "x-omniduplex-asr-signature"
DOMAIN = b"omniduplex-asr-probe-v1\0"
MAX_PCM = 320000
MAX_AUDIO = 4 * ((MAX_PCM + 2) // 3)
MAX_BODY = MAX_AUDIO + 8192


def signature(key, proof, raw):
    return hmac.new(key.encode(), DOMAIN + proof.encode("ascii") + b"\0" + raw,
                    hashlib.sha256).hexdigest()


def canonical(text):
    return "".join(ch for ch in unicodedata.normalize("NFKC", text).casefold()
                   if unicodedata.category(ch)[0] in "LNM")


def probe_input(raw):
    body = json.loads(raw)
    if not isinstance(body, dict) or set(body) != {"audio_pcm16", "expected_text"}:
        raise ValueError
    audio, expected = body["audio_pcm16"], body["expected_text"]
    if (not isinstance(audio, str) or len(audio) > MAX_AUDIO
            or not isinstance(expected, str) or not 1 <= len(expected) <= 256
            or not canonical(expected)):
        raise ValueError
    pcm = base64.b64decode(audio, validate=True)
    if not 8000 <= len(pcm) <= MAX_PCM or len(pcm) % 2:
        raise ValueError
    samples = array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    if not any(samples):
        raise ValueError
    floats = array("f", (v / 32768.0 for v in samples))
    if floats.itemsize != 4:
        raise ValueError
    if sys.byteorder != "little":
        floats.byteswap()
    return base64.b64encode(floats.tobytes()).decode("ascii"), canonical(expected)


def install(app, *, key=None, transcribe=recognize):
    from starlette.requests import Request, ClientDisconnect
    from starlette.responses import JSONResponse, Response

    secret = signing_key() if key is None else key
    if not secret or len(secret.encode()) < 32:
        raise RuntimeError("ASR probe signing key is unavailable")
    used = {}
    capacity = asyncio.Semaphore(1)

    async def probe(request: Request):
        proofs = request.headers.getlist(PROOF_HEADER)
        signatures = request.headers.getlist(SIGNATURE_HEADER)
        if (request.url.query or "origin" in request.headers
                or len(proofs) != 1 or len(signatures) != 1 or len(signatures[0]) != 64):
            return Response(status_code=401)
        proof = proofs[0]
        try:
            route = asr_descriptor(verify(proof, secret, allow_asr_parameters=True))
        except ValueError:
            return Response(status_code=401)
        if capacity.locked():
            return Response(status_code=503)
        async with capacity:
            try:
                async with asyncio.timeout(4):
                    raw = bytearray()
                    async for chunk in request.stream():
                        if len(raw) + len(chunk) > MAX_BODY:
                            return Response(status_code=413)
                        raw.extend(chunk)
                raw = bytes(raw)
                if not hmac.compare_digest(signatures[0], signature(secret, proof, raw)):
                    return Response(status_code=401)
                # Recheck expiry after body IO; never accept a delayed/replayed probe.
                asr_descriptor(verify(proof, secret, allow_asr_parameters=True))
                current = time.monotonic()
                for ref, expiry in list(used.items()):
                    if expiry <= current:
                        del used[ref]
                fingerprint = hashlib.sha256(proof.encode("ascii")).hexdigest()
                if fingerprint in used:
                    return Response(status_code=409)
                if len(used) >= 1024:
                    return Response(status_code=503)
                audio, expected = probe_input(raw)
                used[fingerprint] = current + 70
            except (ClientDisconnect, TimeoutError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
                return Response(status_code=400)
            start = time.perf_counter()
            code = "asr_failed"

            async def recognize_only():
                if streaming_model(route["model_id"]):
                    # Explicit probe only; exercise the actual WS path and pace
                    # sample upload rather than disguising a batch as a stream.
                    stream = RemoteASRStream(route, lambda _: None)
                    try:
                        raw = base64.b64decode(audio, validate=True)
                        for i in range(0, len(raw), FRAME_BYTES):
                            stream.append(raw[i:i + FRAME_BYTES])
                            await asyncio.sleep(.020)
                        text = await stream.finish()
                    finally:
                        stream.cancel()
                else:
                    text = await transcribe(route, audio)
                if not text.strip():
                    return "asr_empty"
                return "ok" if canonical(text) == expected else "asr_mismatch"

            async def disconnected():
                while True:
                    if (await request.receive())["type"] == "http.disconnect":
                        return

            tasks = (asyncio.create_task(recognize_only()), asyncio.create_task(disconnected()))
            try:
                async with asyncio.timeout(25):
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    if tasks[1] in done:
                        return Response(status_code=400)
                    code = tasks[0].result()
            except TimeoutError:
                code = "timeout"
            except (ApiASRError, ValueError, TypeError, AttributeError, UnicodeError):
                code = "asr_failed"
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            elapsed = round((time.perf_counter()-start)*1000)
            return JSONResponse({"code": code, "total_ms": elapsed}, headers={"Cache-Control":"no-store"})

    app.add_route(PATH, probe, methods=["POST"], include_in_schema=False)
