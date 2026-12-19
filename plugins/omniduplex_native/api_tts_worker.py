"""Private, full-duplex Unix socket for the API TTS stage."""

import argparse
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
import logging
import os
from pathlib import Path
import re
import time

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from omniduplex_native.api_capacity import Admission, capacity_from_env
from omniduplex_native.api_tts import ADAPTERS, ResponseTTS, TTSError, settings_from_env
from omniduplex_native.api_tts_profile import MAX_TEXT, SOCKET_PATH, parameter_rules, resolve_parameters, voice_profile
from omniduplex_native.api_tts_routes import descriptor, resolver_from_env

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


def create_app(settings, *, max_concurrent=4, env=os.environ, resolver=None):
    profile, voice, _, _, mode, _ = settings
    voices = list(dict.fromkeys([*voice_profile(profile.name, profile.model).get("voices", []), voice]))
    capacity = Admission(max_concurrent)
    connections = {}

    async def close_pool(pool):
        await asyncio.gather(*(ws.close() for ws in pool.values()), return_exceptions=True)

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=5),
                                     trust_env=False, follow_redirects=False) as http:
            app.state.http = http
            yield
            await asyncio.gather(*(close_pool(pool) for _, pool in connections.values()))

    async def health(request):
        return Response(status_code=204)

    async def status(request):
        return JSONResponse({**capacity.snapshot(), "provider": profile.name, "input_mode": mode},
                            headers={"Cache-Control": "no-store"})

    async def parameters(request):
        selected = request.query_params.get("voice", voice)
        if selected not in voices:
            return JSONResponse({"error": "Unsupported TTS voice"}, status_code=400)
        rules = parameter_rules(profile.name, profile.model, selected)
        if "voice" not in request.query_params:
            for option in voices:
                rules.update(parameter_rules(profile.name, profile.model, option))
        return JSONResponse({"provider": profile.name, "model": profile.model, "voice": voice,
                             "voices": voices, "parameters": {
                                 key: {**rule, "effective_default": profile.parameters.get(key, rule["default"])}
                                 for key, rule in rules.items()
                             }}, headers={"Cache-Control": "no-store"})

    async def synthesize(ws):
        if not capacity.try_acquire():
            await ws.close(code=1013)
            return
        response = reader = None
        pool = {}
        started = time.monotonic()
        timings = {}
        try:
            await ws.accept()
            first = await asyncio.wait_for(ws.receive_text(), 5)
            initial, done, session, overrides, route = input_frame(first, first=True)
            http = ws.app.state.http
            active_env, active_voices = env, voices
            selected = settings
            if route is not None:
                if resolver is None:
                    raise TTSError("Managed TTS worker is unavailable")
                selected, active_env, active_voices = await resolver.select(route, http)
                session += ":" + route["route"]
            request_profile, request_voice, request_language, request_instruct, request_mode, fallback = selected
            if overrides:
                request_voice = overrides.pop("voice", request_voice)
                if request_voice not in active_voices:
                    raise ValueError("Unsupported TTS voice")
                rules = parameter_rules(request_profile.name, request_profile.model, request_voice)
                baseline = {key: value for key, value in request_profile.parameters.items() if key in rules and value is not None}
                values = resolve_parameters(request_profile.name, request_profile.model, request_voice, {**baseline, **overrides})
                request_profile = replace(request_profile, parameters=values)
                request_language, request_instruct = values.get("language"), values.get("instructions", "")
            stored_at, pool = connections.pop(session, (started, {}))
            if started - stored_at > 30:
                await close_pool(pool)
                pool = {}
            primary = ADAPTERS[request_profile.name](request_profile, request_voice, request_language, request_instruct,
                                                     pool, env=active_env, http=http)
            alternate = None
            if fallback:
                alternate_profile, alternate_voice = fallback
                alternate = ADAPTERS[alternate_profile.name](alternate_profile, alternate_voice,
                                                              alternate_profile.parameters.get("language", "Chinese"),
                                                              "", pool, env={}, http=http)
            response = ResponseTTS(primary, alternate)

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
            await asyncio.wait((reader, response.worker), return_when=asyncio.FIRST_COMPLETED)
            if reader.done():
                await reader
            await response.worker
            logger.info("API TTS completed provider=%s %s", profile.name, timings)
            if pool and session not in connections:
                if len(connections) >= 64:
                    _, oldest = connections.pop(next(iter(connections)))
                    await close_pool(oldest)
                connections[session] = (time.monotonic(), pool)
                pool = {}
            await ws.send_json({"done": True, "timings": timings})
        except (WebSocketDisconnect, OSError):
            pass
        except (TTSError, TimeoutError, ValueError, TypeError, KeyError):
            logger.warning("API TTS synthesis failed provider=%s", profile.name)
            try:
                await ws.send_json({"error": "API TTS synthesis failed"})
            except (WebSocketDisconnect, OSError, RuntimeError):
                pass
        finally:
            try:
                if reader is not None:
                    reader.cancel()
                    await asyncio.gather(reader, return_exceptions=True)
                if response is not None:
                    await response.cancel()
                await close_pool(pool)
            finally:
                capacity.release()

    return Starlette(routes=[Route("/health", health), Route("/status", status), Route("/parameters", parameters),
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
        settings = settings_from_env()
        resolver = resolver_from_env()
        capacity = capacity_from_env("OMNI_TTS_API_MAX_CONCURRENT")
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    import uvicorn
    Path(SOCKET_PATH).parent.mkdir(mode=0o700, exist_ok=True)
    uvicorn.run(create_app(settings, max_concurrent=capacity, resolver=resolver), uds=SOCKET_PATH,
                access_log=False, ws_max_size=MAX_MESSAGE, ws_max_queue=8, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
