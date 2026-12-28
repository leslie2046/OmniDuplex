"""Private, full-duplex Unix socket for the API TTS stage."""

import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
import re
import time

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from omniduplex_native import otel_logs
from omniduplex_native.api_capacity import Admission, capacity_from_env
from omniduplex_native.api_tts import ADAPTERS, ResponseTTS, Seed3Failure, TTSError, TTSTiming
from omniduplex_native.api_tts_connections import SessionConnections, connection_scope
from omniduplex_native.api_tts_profile import MAX_TEXT, SOCKET_PATH
from omniduplex_native.api_tts_routes import TTSResolver, descriptor, resolver_from_env
from omniduplex_native.api_resolver_cache import cache_lifespan
from omniduplex_native.api_resolver_http import resolver_http_client
from omniduplex_native.api_tts_preconnect import parameters as apply_parameters, endpoint as preconnect_endpoint

INTERNAL_URL = "http://tts-api"
MAX_MESSAGE = MAX_TEXT * 6 + 1024
SENTENCE_END = re.compile(r'[。！？!?\n]+|\.(?=\s)')
logger = logging.getLogger("uvicorn.error")


def take_sentences(pending):
    start = 0
    chunks = []
    for match in SENTENCE_END.finditer(pending):
        end = match.end()
        chunks.append(pending[start:end])
        start = end
    return chunks, pending[start:]


def input_frame(message, *, first):
    if not isinstance(message, str) or len(message) > MAX_MESSAGE:
        raise ValueError("Invalid API TTS message")
    data = json.loads(message)
    fields = {"text", "done"} | ({"session", "parameters", "route"} if first else set())
    if not isinstance(data, dict) or set(data) - fields or not data.keys() & {"text", "done"}:
        raise ValueError("Invalid API TTS message")
    text, done = data.get("text", ""), data.get("done", False)
    if not isinstance(text, str) or type(done) is not bool or (not text and not done):
        raise ValueError("Invalid API TTS input")
    session = data.get("session")
    if first and (not isinstance(session, str) or not 1 <= len(session) <= 256):
        raise ValueError("Missing API TTS session")
    parameters = data.get("parameters", {})
    if not isinstance(parameters, dict):
        raise ValueError("Invalid API TTS parameters")
    return text, done, session, parameters, descriptor(data["route"]) if "route" in data else None


def create_app(resolver, *, max_concurrent=4):
    capacity = Admission(max_concurrent)
    from omniduplex_native.inference_capacity import report_loaded
    report_loaded(capacity.limit, "worker")
    connections = SessionConnections()

    async def sweep_idle():
        while True:
            await asyncio.sleep(2)
            await connections.sweep()

    @asynccontextmanager
    async def lifespan(app):
        logs = otel_logs.configure("tts")
        if logs:
            otel_logs.emit("tts", "runtime.started")
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=5),
                                         trust_env=False, follow_redirects=False) as http, resolver_http_client() as resolver_http, cache_lifespan() as cache:
                app.state.http = http
                app.state.resolver_http = resolver_http
                app.state.resolver_cache = cache
                sweep = asyncio.create_task(sweep_idle())
                try:
                    yield
                finally:
                    sweep.cancel()
                    await asyncio.gather(sweep, return_exceptions=True)
                    await connections.shutdown()
        finally:
            if logs:
                await asyncio.to_thread(otel_logs.shutdown, "tts")

    async def health(request):
        return Response(status_code=204)

    async def status(request):
        return JSONResponse(capacity.snapshot(),
                            headers={"Cache-Control": "no-store"})

    async def close_session(request):
        try:
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 2048:
                    raise ValueError
                raw.extend(chunk)
            payload = json.loads(raw)
            session = payload.get("session")
            if not isinstance(session, str) or not 1 <= len(session) <= 256 or set(payload) != {"session"}:
                raise ValueError
        except (ValueError, AttributeError, TypeError):
            return Response(status_code=400)
        await connections.close_session(session)
        return Response(status_code=204)

    async def synthesize(ws):
        if not capacity.try_acquire():
            otel_logs.emit("tts", "worker.capacity_rejected")
            await ws.close(code=1013)
            return
        response = reader = closing = resolution = None
        lease = None
        provider = None
        outcome = "failed"
        diagnostic = TTSTiming()
        started = diagnostic.started
        timings = {}
        try:
            await ws.accept()
            diagnostic.mark("accepted_ms")
            first = await asyncio.wait_for(ws.receive_text(), 5)
            diagnostic.mark("first_frame_ms")
            initial, done, session, overrides, route = input_frame(first, first=True)
            http = ws.app.state.http
            if route is None:
                outcome = "invalid"
                await ws.send_json({"error": "API TTS requires an application model binding"})
                return
            lease = connections.begin(session)
            closing = asyncio.create_task(lease.closing.wait())
            if "voice" in overrides and not isinstance(overrides["voice"], str):
                raise ValueError("Invalid TTS voice")
            diagnostic.mark("resolver_start_ms")
            options = {"cache": ws.app.state.resolver_cache} if isinstance(resolver, TTSResolver) else {}
            resolution = asyncio.create_task(resolver.select(route, ws.app.state.resolver_http, timing=diagnostic,
                                                            compact=True, requested_voice=overrides.get("voice"), **options))
            await asyncio.wait((resolution, closing), return_when=asyncio.FIRST_COMPLETED)
            if closing.done():
                outcome = "cancelled"
                await ws.close(code=1000)
                return
            selected, active_env, active_voices = await resolution
            diagnostic.mark("resolver_end_ms")
            request_profile, request_voice, request_language, request_instruct, request_mode, fallback = apply_parameters(
                selected, active_voices, overrides)
            provider = request_profile.name
            scope = connection_scope(route, request_profile, request_voice, request_language, request_instruct, active_env)
            diagnostic.mark("pool_start_ms")
            await connections.take(lease, provider, scope,
                speculative_scope=connection_scope(route, request_profile, request_voice, request_language,
                                                   request_instruct, active_env, speculative=True))
            diagnostic.mark("pool_end_ms")
            if lease.session_closed:
                outcome = "cancelled"
                await ws.close(code=1000)
                return
            primary = ADAPTERS[request_profile.name](request_profile, request_voice, request_language, request_instruct,
                                                     lease.pool, env=active_env, http=http, managed=True,
                                                     reuse_meta=lease.meta,
                                                     retire_idle=lambda sock, reason, meta: connections.retire_socket(
                                                         session, provider, sock, reason, meta))
            response = ResponseTTS(primary, timing=diagnostic)

            async def metric(name, **fields):
                timings[name] = round((time.monotonic() - started) * 1000)
                if name == "tts_first_text":
                    timings["first_text_chars"] = fields["chars"]

            response.start(audio=ws.send_bytes, metric=metric)

            async def feed():
                text, final = initial, done
                pending = ""
                total = 0
                while True:
                    total += len(text)
                    if total > MAX_TEXT:
                        raise TTSError("API TTS input exceeds limit")
                    if request_mode == "delta":
                        if text:
                            await response.append_text(text)
                    else:
                        pending += text
                        if request_mode == "sentence" and not final:
                            chunks, pending = take_sentences(pending)
                            for chunk in chunks:
                                await response.append_text(chunk)
                    if final:
                        if pending:
                            await response.append_text(pending)
                        await response.send_eof()
                        # The connection stays readable so an abort can interrupt
                        # a provider that is flushing its last audio.
                        await ws.receive_text()
                        raise ValueError("API TTS text after end of input")
                    text, final, _, _, _ = input_frame(await ws.receive_text(), first=False)

            reader = asyncio.create_task(feed())
            await asyncio.wait((reader, response.worker, closing), return_when=asyncio.FIRST_COMPLETED)
            if closing.done():
                outcome = "cancelled"
                await ws.close(code=1000)
                return
            if reader.done():
                await reader
            await response.worker
            logger.info("API TTS completed provider=%s %s", provider, timings)
            await connections.finish(lease, True)
            lease = None
            # This terminal metadata travels with this exact private Stage request.
            # It cannot be inferred from round index, wall-clock logs or PCM.
            from omniduplex_native.tts_performance import from_worker
            timings.update(from_worker(diagnostic))
            await ws.send_json({"done": True, "timings": timings})
            outcome = "success"
        except (WebSocketDisconnect, OSError):
            outcome = "cancelled"
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except (TTSError, TimeoutError, ValueError, TypeError, KeyError) as exc:
            seed = exc if isinstance(exc, Seed3Failure) else None
            outcome = "timeout" if isinstance(exc, TimeoutError) or (seed and seed.kind == "timeout") else "failed"
            logger.warning("API TTS synthesis failed provider=%s phase=%s outcome=%s exception_class=%s "
                           "upstream_phase=%s kind=%s reused=%s http_status=%s close_code=%s "
                           "error_type=%s error_code=%s param=%s first_text_attempted=%s first_audio_attempted=%s",
                           provider, "synthesis" if response is not None else "admission",
                           outcome, type(exc).__name__,
                           seed.phase if seed else None, seed.kind if seed else None,
                           getattr(response.primary, "reused", None) if response is not None else None,
                           seed.http_status if seed else None, seed.close_code if seed else None,
                           seed.error_type if seed else None, seed.error_code if seed else None,
                           seed.param if seed else None, "tts_first_text" in timings, "tts_first_audio" in timings)
            try:
                await ws.send_json({"error": "API TTS synthesis failed"})
            except (WebSocketDisconnect, OSError, RuntimeError):
                pass
        finally:
            try:
                tasks = [task for task in (reader, closing, resolution) if task is not None]
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                if response is not None:
                    await response.cancel()
                if lease is not None:
                    await connections.finish(lease, outcome == "success")
            finally:
                capacity.release()
                diagnostic.mark("total_ms")
                summary = {"request_ref": diagnostic.ref, "connection_id": diagnostic.connection_id,
                           "provider": provider, "outcome": outcome, "reused": diagnostic.reused,
                           "preconnected": diagnostic.preconnected,
                           **diagnostic.points}
                logger.info("API TTS timing %s", json.dumps(summary, separators=(",", ":")))
                otel_logs.emit_detail("tts", "provider.request.timing.finished", provider=provider,
                                      request_ref=diagnostic.ref, connection_id=diagnostic.connection_id,
                                      reused=diagnostic.reused, outcome=outcome,
                                      timing=diagnostic.points, duration_ms=diagnostic.points["total_ms"])
                otel_logs.emit("tts", "request.finished", outcome=outcome,
                               duration_ms=(time.monotonic() - started) * 1000)

    from omniduplex_native.api_resolver_prewarm import WarmupEndpoint, tts_input
    warm = WarmupEndpoint(lambda app: app.state.resolver_cache if isinstance(resolver, TTSResolver) else None,
        lambda app, route, voice, temporary: resolver.select(route, app.state.resolver_http, compact=True,
                                                 requested_voice=voice, cache=temporary), tts_input)
    preconnect, cancel_preconnect = preconnect_endpoint(connections, resolver, capacity)
    return Starlette(routes=[Route("/resolver/prewarm", warm.endpoint, methods=["POST"]),
                            Route("/session/preconnect", preconnect, methods=["POST"]),
                            Route("/session/preconnect/cancel", cancel_preconnect, methods=["POST"]),
                            Route("/health", health), Route("/status", status),
                             Route("/session/close", close_session, methods=["POST"]),
                             WebSocketRoute("/synthesize", synthesize)], lifespan=lifespan)


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true")
    group.add_argument("--status", action="store_true")
    args = parser.parse_args()
    if args.check or args.status:
        try:
            with httpx.Client(transport=httpx.HTTPTransport(uds=SOCKET_PATH), timeout=2,
                              trust_env=False) as http:
                response = http.get(INTERNAL_URL + ("/status" if args.status else "/health"))
                response.raise_for_status()
                if args.status:
                    print(json.dumps(response.json(), sort_keys=True))
        except (httpx.HTTPError, ValueError):
            raise SystemExit("API TTS worker unavailable") from None
        return
    try:
        resolver = resolver_from_env()
        capacity = capacity_from_env("OMNI_TTS_API_MAX_CONCURRENT")
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    import uvicorn
    Path(SOCKET_PATH).parent.mkdir(mode=0o700, exist_ok=True)
    uvicorn.run(create_app(resolver, max_concurrent=capacity), uds=SOCKET_PATH,
                access_log=False, ws_max_size=MAX_MESSAGE, ws_max_queue=8, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
