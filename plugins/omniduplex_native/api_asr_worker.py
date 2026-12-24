"""Separate CPU ASR worker. Audio and transcripts are transient, not logged."""
import argparse
import asyncio
from contextlib import nullcontext
import json
import logging
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.requests import ClientDisconnect

from omniduplex_native import otel_logs
from omniduplex_native.api_capacity import Admission, DEFAULT_CAPACITY, capacity_from_env
from omniduplex_native.api_worker_metrics import worker_lifespan
from omniduplex_native.api_request_metrics import RequestMetrics
from omniduplex_native.api_rpc_trace import trace_head_call, finish_span
from omniduplex_native.api_asr import (ApiASRError, ApiASRTimeout, MAX_AUDIO_B64, MAX_RESPONSE, TIMEOUT,
                                        pcm_to_wav, transcribe, transcript)
from omniduplex_native.api_asr_routes import asr_descriptor, resolver_from_env

SOCKET_PATH = "/run/omniduplex-api/asr-worker/stage.sock"
INTERNAL_URL = "http://asr-api"
MAX_BODY = MAX_AUDIO_B64 + 4096
MAX_CONCURRENT = DEFAULT_CAPACITY


async def recognize_until_disconnect(request, resolver, route, wav, provider_transcribe, *, observation=None):
    def phase(name):
        return observation.phase(name) if observation is not None else nullcontext()

    async def work():
        with phase("route_resolve"):
            config = await resolver.select(route)
        with phase("provider_total"):
            return transcript(await provider_transcribe(config, wav))

    async def disconnected():
        while True:
            if (await request.receive())["type"] == "http.disconnect":
                return

    tasks = (asyncio.create_task(work()), asyncio.create_task(disconnected()))
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if tasks[1] in done:
            raise ClientDisconnect()
        return tasks[0].result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def create_app(resolver, provider_transcribe=transcribe, *, max_concurrent=None):
    capacity = Admission(MAX_CONCURRENT if max_concurrent is None else max_concurrent)
    from omniduplex_native.inference_capacity import report_loaded
    report_loaded(capacity.limit, "worker")
    metrics = RequestMetrics("asr")

    async def health(request):
        return Response(status_code=204)

    async def status(request):
        return JSONResponse(capacity.snapshot(), headers={"Cache-Control": "no-store"})

    async def recognize(request):
        # Bound concurrent accepted bodies and upstream calls.
        span = metrics.tracing.start("asr", request.headers.getlist("traceparent"))
        if not capacity.try_acquire():
            otel_logs.emit("asr", "worker.capacity_rejected")
            finish_span(span, "capacity_exhausted")
            return Response(status_code=503)
        observation = metrics.begin(span=span)
        outcome = "failed"
        try:
            try:
                async with asyncio.timeout(TIMEOUT + 4):
                    with observation.phase("request_parse"):
                        raw = bytearray()
                        async for chunk in request.stream():
                            if len(raw) + len(chunk) > MAX_BODY:
                                outcome = "too_large"
                                return Response(status_code=413)
                            raw.extend(chunk)
                        body = json.loads(raw)
                        if not isinstance(body, dict) or set(body) != {"route", "audio"}:
                            raise ValueError
                        route = asr_descriptor(body["route"])
                    try:
                        with observation.phase("audio_encode"):
                            wav = pcm_to_wav(body["audio"])
                    except ApiASRError:
                        outcome = "invalid"
                        return Response(status_code=400)
                    text = await recognize_until_disconnect(request, resolver, route, wav, provider_transcribe,
                                                            observation=observation)
                    outcome = "success" if text else "empty"
                    return JSONResponse({"text": text}, headers={"Cache-Control": "no-store"})
            except ClientDisconnect:
                outcome = "cancelled"
                return Response(status_code=400)
            except (ValueError, TypeError, KeyError, RecursionError, UnicodeError):
                outcome = "invalid"
                return Response(status_code=400)
            except (TimeoutError, ApiASRTimeout) as exc:
                outcome = "timeout"
                logging.getLogger("uvicorn.error").warning(
                    "API ASR request failed phase=transcription outcome=timeout exception_class=%s",
                    type(exc).__name__,
                )
                return Response(status_code=504)
            except ApiASRError as exc:
                outcome = getattr(exc, "outcome", "failed")
                logging.getLogger("uvicorn.error").warning(
                    "API ASR request failed phase=transcription outcome=%s http_status=%s exception_class=%s",
                    outcome, getattr(exc, "http_status", None), type(exc).__name__,
                )
                return Response(status_code=502)
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            capacity.release()
            observation.finish(outcome)

    return Starlette(routes=[Route("/health", health), Route("/status", status), Route("/transcribe", recognize, methods=["POST"])],
                     lifespan=worker_lifespan("asr", capacity, metrics))


@trace_head_call("asr")
async def recognize(route, audio, *, socket_path=SOCKET_PATH, transport=None, _trace_headers=None):
    """Head client; only opaque route and one normalized PCM payload cross UDS."""
    try:
        route = asr_descriptor(route)
        if not isinstance(audio, str) or not audio or len(audio) > MAX_AUDIO_B64:
            raise ValueError
        async with asyncio.timeout(TIMEOUT + 6):
            async with httpx.AsyncClient(transport=transport or httpx.AsyncHTTPTransport(uds=socket_path),
                    base_url=INTERNAL_URL, timeout=httpx.Timeout(TIMEOUT + 5, connect=2),
                    trust_env=False, follow_redirects=False) as client:
                async with client.stream("POST", "/transcribe", json={"route": route, "audio": audio},
                                         headers=_trace_headers) as response:
                    failures = {
                        400: "API ASR worker rejected invalid request",
                        413: "API ASR worker request too large",
                        502: "API ASR upstream recognition failed",
                        503: "API ASR worker capacity exhausted",
                        504: "API ASR worker timeout",
                    }
                    if response.status_code != 200:
                        raise ApiASRError(failures.get(response.status_code,
                            "API ASR worker request failed"))
                    raw = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=8192):
                        if len(raw) + len(chunk) > MAX_RESPONSE:
                            raise ValueError
                        raw.extend(chunk)
        data = json.loads(raw)
        if not isinstance(data, dict) or set(data) != {"text"}:
            raise ValueError
        return transcript(data["text"])
    except (httpx.TimeoutException, TimeoutError):
        raise ApiASRTimeout("API ASR worker timeout") from None
    except (httpx.HTTPError, ValueError, KeyError, TypeError, RecursionError, UnicodeError):
        raise ApiASRError("API ASR worker unavailable or invalid response") from None


class EmptyASRTranscript(ApiASRError):
    """A successful upstream request yielded no usable text."""


class ManagedASRRequestFailure(ApiASRError):
    """The admitted ASR call failed; the session and route remain valid."""


async def committed_transcript(route_json, payload):
    if (not isinstance(payload, dict) or payload.get("format") != "pcm_f32le"
            or payload.get("sample_rate_hz") != 16000):
        raise ApiASRError("Invalid committed ASR audio")
    try:
        route = asr_descriptor(json.loads(route_json))
    except (ValueError, TypeError, RecursionError):
        raise ApiASRError("Invalid ASR route") from None
    try:
        text = await recognize(route, payload.get("audio"))
    except ApiASRError as exc:
        raise ManagedASRRequestFailure(str(exc)) from None
    if not text:
        # Do not manufacture an utterance or silently reroute empty results.
        raise EmptyASRTranscript("API ASR returned no transcript")
    return text


def check_worker():
    with httpx.Client(transport=httpx.HTTPTransport(uds=SOCKET_PATH), timeout=2,
                      trust_env=False) as client:
        client.get(INTERNAL_URL + "/health").raise_for_status()


def worker_status(socket_path=SOCKET_PATH):
    with httpx.Client(transport=httpx.HTTPTransport(uds=socket_path), timeout=2,
                      trust_env=False, follow_redirects=False) as client:
        response = client.get(INTERNAL_URL + "/status")
        response.raise_for_status()
        return response.json()


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument("--check", action="store_true")
    commands.add_argument("--status", action="store_true")
    args = parser.parse_args()
    if args.status:
        try:
            print(json.dumps(worker_status(), sort_keys=True))
        except (httpx.HTTPError, ValueError):
            raise SystemExit("API worker status unavailable") from None
        return
    if args.check:
        try:
            check_worker()
        except httpx.HTTPError:
            raise SystemExit("API ASR worker is not ready") from None
        return
    try:
        resolver = resolver_from_env()
    except ValueError:
        raise SystemExit("Invalid API ASR worker resolver") from None
    import uvicorn
    Path(SOCKET_PATH).parent.mkdir(mode=0o700, exist_ok=True)
    try:
        max_concurrent = capacity_from_env("OMNI_ASR_API_MAX_CONCURRENT")
    except ValueError:
        raise SystemExit("Invalid OMNI_ASR_API_MAX_CONCURRENT") from None
    uvicorn.run(create_app(resolver, max_concurrent=max_concurrent), uds=SOCKET_PATH, access_log=False, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
