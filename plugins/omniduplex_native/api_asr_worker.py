"""Separate CPU ASR worker; audio remains transient and never enters telemetry."""
import argparse
import asyncio
from contextlib import asynccontextmanager, nullcontext
import json
import logging
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect
from starlette.requests import ClientDisconnect

from omniduplex_native import otel_logs
from omniduplex_native.provider_observation import ProviderObservation
from omniduplex_native.api_capacity import Admission, DEFAULT_CAPACITY, capacity_from_env
from omniduplex_native.api_request_metrics import RequestMetrics
from omniduplex_native.api_asr import (ApiASRError, ApiASRTimeout, MAX_AUDIO_B64, MAX_RESPONSE, TIMEOUT,
                                        pcm_to_wav, transcribe, transcript)
from omniduplex_native.api_asr_routes import ASRResolver, asr_descriptor, resolver_from_env
from omniduplex_native.asr_model_profiles import streaming_model
from omniduplex_native.api_asr_connections import ASRSessionConnections, session_scope, valid_session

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
        telemetry = ProviderObservation("asr", config, "http")
        telemetry.start()
        outcome = "cancelled"
        try:
            with phase("provider_total"):
                result = transcript(await provider_transcribe(config, wav))
            telemetry.result("final", text=result)
            outcome = "success" if result else "empty"
            return result
        except Exception as exc:
            outcome = getattr(exc, "outcome", "failed")
            telemetry.exception(exc, phase="transcription", outcome=outcome)
            raise
        finally:
            telemetry.finish(outcome)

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


def create_app(resolver, provider_transcribe=transcribe, *, max_concurrent=None,
               provider_stream=None, provider_connector=None, idle_seconds=None):
    capacity = Admission(MAX_CONCURRENT if max_concurrent is None else max_concurrent)
    from omniduplex_native.inference_capacity import report_loaded
    report_loaded(capacity.limit, "worker")
    metrics = RequestMetrics("asr")
    connections = ASRSessionConnections(max_idle=capacity.limit, **(
        {} if idle_seconds is None else {"idle_seconds": idle_seconds}))

    @asynccontextmanager
    async def lifespan(app):
        async with otel_logs.worker_lifespan("asr")(app):
            async with (resolver.lifespan() if isinstance(resolver, ASRResolver) else nullcontext(resolver)) as active:
                app.state.resolver = active
                try:
                    yield
                finally:
                    await connections.shutdown()

    async def close_session(request):
        try:
            # Private Unix socket, intentionally no user-controlled upstream address.
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 2048:
                    raise ValueError
                raw.extend(chunk)
            data = json.loads(raw)
            if not isinstance(data, dict) or set(data) != {"session"} or not valid_session(data["session"]):
                raise ValueError
        except (ValueError, TypeError, KeyError, ClientDisconnect):
            return Response(status_code=400)
        await connections.close_session(data["session"])
        return Response(status_code=204)

    async def health(request):
        return Response(status_code=204)

    async def status(request):
        return JSONResponse(capacity.snapshot(), headers={"Cache-Control": "no-store"})

    async def recognize(request):
        # Bound concurrent accepted bodies and upstream calls.
        if not capacity.try_acquire():
            otel_logs.emit("asr", "worker.capacity_rejected")
            return Response(status_code=503)
        observation = metrics.begin()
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
                        if streaming_model(route["model_id"]):
                            raise ValueError("Streaming route cannot use batch worker")
                    try:
                        with observation.phase("audio_encode"):
                            wav = pcm_to_wav(body["audio"])
                    except ApiASRError:
                        outcome = "invalid"
                        return Response(status_code=400)
                    text = await recognize_until_disconnect(request, getattr(request.app.state, "resolver", resolver),
                                                            route, wav, provider_transcribe,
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

    async def stream_recognition(websocket):
        from omniduplex_native.volcengine_asr import (
            stream, streaming_model, MAX_FRAME_BYTES, MAX_STREAM_SECONDS, SUBCOMMIT,
        )
        if not capacity.try_acquire():
            await websocket.close(code=1013)
            return
        observation = metrics.begin()
        outcome = "failed"
        work = watcher = closing = None
        lease = None
        settled_session = None
        session = None
        phase = "worker_request"
        try:
            await websocket.accept()
            async with asyncio.timeout(MAX_STREAM_SECONDS + 8):
                async with asyncio.timeout(3):
                    initial = await websocket.receive_text()
                    if len(initial) > 4096:
                        raise ValueError
                    data = json.loads(initial)
                    if (not isinstance(data, dict) or set(data) not in ({"route"}, {"route", "session"})
                            or ("session" in data and not valid_session(data["session"]))):
                        raise ValueError
                    route = asr_descriptor(data["route"])
                    session = data.get("session")
                    if not streaming_model(route["model_id"]):
                        raise ValueError
                    phase = "route_resolve"
                    config = await getattr(websocket.app.state, "resolver", resolver).select(route)
                phase = "provider_stream"
                if session is not None and provider_stream is None:
                    lease = connections.begin(session, session_scope(route, config))
                    await connections.take(lease)
                    if lease.closing.is_set():
                        raise WebSocketDisconnect()
                    closing = asyncio.create_task(lease.closing.wait())
                finished = asyncio.Event()

                async def frames():
                    while True:
                        event = await websocket.receive()
                        if event["type"] == "websocket.disconnect":
                            raise WebSocketDisconnect()
                        binary = event.get("bytes")
                        if binary is not None:
                            if not binary or len(binary) > MAX_FRAME_BYTES or len(binary) % 4:
                                raise ValueError
                            yield binary
                        elif event.get("text") == '{"segment":true}':
                            yield SUBCOMMIT
                        elif event.get("text") == '{"finish":true}':
                            finished.set()
                            return
                        else:
                            raise ValueError

                async def partial(text):
                    await websocket.send_json({"partial": transcript(text)})

                async def disconnect_after_finish():
                    await finished.wait()
                    # frames() has now relinquished the receive side.
                    await websocket.receive()
                    raise WebSocketDisconnect()

                options = {}
                if provider_stream is None:
                    options["lease"] = lease
                    if provider_connector is not None:
                        options["connector"] = provider_connector
                work = asyncio.create_task((provider_stream or stream)(config, frames(), partial, **options))
                watcher = asyncio.create_task(disconnect_after_finish())
                done, _ = await asyncio.wait(tuple(t for t in (work, watcher, closing) if t is not None),
                                             return_when=asyncio.FIRST_COMPLETED)
                if closing is not None and closing in done:
                    raise WebSocketDisconnect()
                if watcher in done:
                    watcher.result()
                text = transcript(work.result())
                if not finished.is_set():
                    raise ValueError
                # Publish a settled lease before the final. Head may immediately
                # adopt the exact input and start its next turn using this scope.
                if lease is not None:
                    if lease.closing.is_set():
                        raise WebSocketDisconnect()
                    settled_session = lease.session
                    await connections.finish(lease, True)
                    lease = None
                await websocket.send_json({"final": text})
                outcome = "success" if text else "empty"
                try:
                    await websocket.close()
                except (RuntimeError, OSError, WebSocketDisconnect):
                    pass
        except WebSocketDisconnect:
            outcome = "cancelled"
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except (TimeoutError, ApiASRTimeout):
            outcome = "timeout"
            logging.getLogger("uvicorn.error").warning(
                "stream_asr_worker_failure phase=%s kind=timeout", phase)
            try:
                await websocket.close(code=1011)
            except (RuntimeError, OSError, WebSocketDisconnect):
                pass
        except (ApiASRError, ValueError, TypeError, KeyError, RecursionError, UnicodeError, RuntimeError, OSError) as exc:
            status = getattr(exc, "http_status", None)
            logging.getLogger("uvicorn.error").warning(
                "stream_asr_worker_failure phase=%s kind=%s http_status=%s", phase,
                "asr_error" if isinstance(exc, ApiASRError) else "invalid_request_or_transport",
                status if type(status) is int and 100 <= status <= 599 else None)
            try:
                await websocket.close(code=1011)
            except (RuntimeError, OSError, WebSocketDisconnect):
                pass
        finally:
            try:
                tasks = [task for task in (work, watcher, closing) if task is not None]
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                if lease is not None:
                    await connections.finish(lease, False)
                if phase == "route_resolve" and session is not None:
                    await connections.retire_session(session)
                if settled_session is not None and outcome not in ("success", "empty"):
                    await connections.close_session(settled_session)
            finally:
                capacity.release()
                observation.finish(outcome)

    from omniduplex_native.api_resolver_prewarm import WarmupEndpoint, route_input
    from dataclasses import replace
    warm = WarmupEndpoint(lambda app: getattr(app.state.resolver, "cache", None),
        lambda app, route, _voice, temporary: replace(app.state.resolver, cache=temporary).select(route), route_input(asr_descriptor))
    from omniduplex_native.api_asr_preconnect import endpoint as preconnect_endpoint
    preconnect=preconnect_endpoint(connections,capacity,resolver,connector=provider_connector,
                                   supported=provider_stream is None)
    return Starlette(routes=[Route("/resolver/prewarm", warm.endpoint, methods=["POST"]),
                            Route("/session/preconnect",preconnect,methods=["POST"]),
                            Route("/health", health), Route("/status", status),
                            Route("/transcribe", recognize, methods=["POST"]),
                            Route("/session/close", close_session, methods=["POST"]),
                            WebSocketRoute("/stream", stream_recognition)],
                     lifespan=lifespan)


async def recognize(route, audio, *, socket_path=SOCKET_PATH, transport=None):
    """Head client; only opaque route and one normalized PCM payload cross UDS."""
    try:
        route = asr_descriptor(route)
        if streaming_model(route["model_id"]):
            raise ValueError("Streaming route cannot use batch recognition")
        if not isinstance(audio, str) or not audio or len(audio) > MAX_AUDIO_B64:
            raise ValueError
        async with asyncio.timeout(TIMEOUT + 6):
            async with httpx.AsyncClient(transport=transport or httpx.AsyncHTTPTransport(uds=socket_path),
                    base_url=INTERNAL_URL, timeout=httpx.Timeout(TIMEOUT + 5, connect=2),
                    trust_env=False, follow_redirects=False) as client:
                async with client.stream("POST", "/transcribe", json={"route": route, "audio": audio}) as response:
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


async def close_realtime_asr(scope, *, socket_path=SOCKET_PATH, transport=None):
    """Best-effort tombstone of one private reuse scope.

    Scope IDs are generated only by the owning Head's per-session buffer.
    A delayed close cannot invalidate a newer scope. The Worker sweeps idle
    sockets independently if it is unreachable during teardown.
    """
    if not isinstance(scope, str) or not 1 <= len(scope) <= 256:
        return
    try:
        async with asyncio.timeout(.75), httpx.AsyncClient(
            transport=transport or httpx.AsyncHTTPTransport(uds=socket_path),
            timeout=.6, trust_env=False, follow_redirects=False,
        ) as client:
            response = await client.post(INTERNAL_URL + "/session/close", json={"session": scope})
            response.raise_for_status()
    except (httpx.HTTPError, OSError, TimeoutError):
        return


class RemoteASRStream:
    """Head-side one-input stream with bounded, nonblocking audio enqueue."""

    def __init__(self, route, on_partial, *, session_id=None, socket_path=SOCKET_PATH, connector=None):
        from omniduplex_native.volcengine_asr import streaming_model
        route = asr_descriptor(route)
        if not streaming_model(route["model_id"]):
            raise ValueError("Unsupported stream ASR route")
        if session_id is not None and (not isinstance(session_id, str) or not 1 <= len(session_id) <= 256):
            raise ValueError("Invalid private ASR session scope")
        self.route = route
        self.session_id = session_id
        self.on_partial = on_partial
        self.socket_path = socket_path
        self.connector = connector
        self.frames = asyncio.Queue(maxsize=128)
        self.pending_raw = b""
        self.ending = False
        self.failed = False
        self.task = asyncio.create_task(self._run())
        self.task.add_done_callback(self._consume)

    @staticmethod
    def _consume(task):
        if not task.cancelled():
            task.exception()

    def append(self, raw):
        from omniduplex_native.volcengine_asr import FRAME_BYTES
        if self.ending or self.failed or self.task.done() or not raw or len(raw) % 4:
            self.cancel()
            raise ManagedASRRequestFailure("Streaming ASR input unavailable")
        try:
            # Preserve nominal 20ms packet boundaries across arbitrary Head
            # append sizes (e.g. 32ms scorer frames); flush only the real tail.
            combined = self.pending_raw + bytes(raw)
            full = len(combined) // FRAME_BYTES * FRAME_BYTES
            for i in range(0, full, FRAME_BYTES):
                self.frames.put_nowait(combined[i:i + FRAME_BYTES])
            self.pending_raw = combined[full:]
        except asyncio.QueueFull:
            self.cancel()
            raise ManagedASRRequestFailure("Streaming ASR input backlog exceeded") from None

    def segment(self):
        """Queue a provider-only boundary after already enqueued audio."""
        from omniduplex_native.volcengine_asr import SUBCOMMIT
        if self.ending or self.failed or self.task.done():
            return
        try:
            # Keep the <20ms remainder for subsequent real audio or final flush.
            self.frames.put_nowait(SUBCOMMIT)
        except asyncio.QueueFull:
            # Optional segment hint; omit it under pressure rather than losing
            # admitted PCM. Provider auto-segmentation remains available.
            return

    def cancel(self):
        self.failed = True
        self.pending_raw = b""
        self.task.cancel()
        while not self.frames.empty():
            self.frames.get_nowait()

    async def finish(self):
        if self.failed:
            raise ManagedASRRequestFailure("Streaming ASR unavailable")
        if not self.ending:
            self.ending = True
            try:
                async with asyncio.timeout(2):
                    if self.pending_raw:
                        await self.frames.put(self.pending_raw)
                        self.pending_raw = b""
                    await self.frames.put(None)
            except TimeoutError:
                self.cancel()
                raise ManagedASRRequestFailure("Streaming ASR input backlog exceeded") from None
        try:
            return await asyncio.shield(self.task)
        except asyncio.CancelledError:
            if self.failed:
                raise ManagedASRRequestFailure("Streaming ASR cancelled") from None
            self.cancel()
            raise

    async def _run(self):
        from websockets.asyncio.client import unix_connect
        from websockets.exceptions import WebSocketException
        from omniduplex_native.volcengine_asr import MAX_STREAM_SECONDS, SUBCOMMIT
        try:
            async with asyncio.timeout(MAX_STREAM_SECONDS + 8):
                async with (self.connector or unix_connect)(
                    path=self.socket_path, uri="ws://asr-api/stream", proxy=None,
                    open_timeout=3, close_timeout=.25, max_size=MAX_RESPONSE, max_queue=8,
                ) as socket:
                    initial = {"route": self.route}
                    if self.session_id is not None:
                        initial["session"] = self.session_id
                    await socket.send(json.dumps(initial, separators=(",", ":")))

                    async def upload():
                        while True:
                            frame = await self.frames.get()
                            if frame is None:
                                await socket.send('{"finish":true}')
                                return
                            if frame is SUBCOMMIT:
                                await socket.send('{"segment":true}')
                                continue
                            await socket.send(frame)

                    async def download():
                        while True:
                            message = await socket.recv()
                            if not isinstance(message, str):
                                raise ValueError
                            value = json.loads(message)
                            if not isinstance(value, dict):
                                raise ValueError
                            if set(value) == {"partial"}:
                                text = transcript(value["partial"])
                                if not self.failed:
                                    self.on_partial(text)
                            elif set(value) == {"final"} and self.ending:
                                return transcript(value["final"])
                            else:
                                raise ValueError

                    sender, reader = asyncio.create_task(upload()), asyncio.create_task(download())
                    try:
                        done, _ = await asyncio.wait((sender, reader), return_when=asyncio.FIRST_COMPLETED)
                        if reader in done:
                            result = reader.result()
                            if not sender.done():
                                await sender
                            return result
                        sender.result()
                        return await reader
                    finally:
                        for task in (sender, reader):
                            task.cancel()
                        await asyncio.gather(sender, reader, return_exceptions=True)
        except (OSError, TimeoutError, WebSocketException, ValueError, TypeError, KeyError, RecursionError, UnicodeError, ApiASRError):
            raise ManagedASRRequestFailure("Streaming ASR transport or recognition failure") from None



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
