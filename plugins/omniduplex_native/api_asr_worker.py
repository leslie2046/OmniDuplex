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
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect
from starlette.requests import ClientDisconnect

from omniduplex_native import otel_logs
from omniduplex_native.api_capacity import Admission, DEFAULT_CAPACITY, capacity_from_env
from omniduplex_native.api_request_metrics import RequestMetrics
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


def create_app(resolver, provider_transcribe=transcribe, *, max_concurrent=None, provider_stream=None):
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

    async def stream_recognition(websocket):
        from omniduplex_native.volcengine_asr import (
            stream, streaming_model, MAX_FRAME_BYTES, MAX_STREAM_SECONDS, SUBCOMMIT,
        )
        if not capacity.try_acquire():
            await websocket.close(code=1013)
            return
        observation = metrics.begin()
        outcome = "failed"
        work = watcher = None
        phase = "worker_request"
        try:
            await websocket.accept()
            async with asyncio.timeout(MAX_STREAM_SECONDS + 8):
                async with asyncio.timeout(3):
                    initial = await websocket.receive_text()
                    if len(initial) > 4096:
                        raise ValueError
                    data = json.loads(initial)
                    if not isinstance(data, dict) or set(data) != {"route"}:
                        raise ValueError
                    route = asr_descriptor(data["route"])
                    if not streaming_model(route["model_id"]):
                        raise ValueError
                    phase = "route_resolve"
                    config = await resolver.select(route)
                phase = "provider_stream"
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

                work = asyncio.create_task((provider_stream or stream)(config, frames(), partial))
                watcher = asyncio.create_task(disconnect_after_finish())
                done, _ = await asyncio.wait((work, watcher), return_when=asyncio.FIRST_COMPLETED)
                if watcher in done:
                    watcher.result()
                text = transcript(work.result())
                if not finished.is_set():
                    raise ValueError
                outcome = "success" if text else "empty"
                await websocket.send_json({"final": text})
                await websocket.close()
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
            tasks = [task for task in (work, watcher) if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            capacity.release()
            observation.finish(outcome)

    return Starlette(routes=[Route("/health", health), Route("/status", status),
                            Route("/transcribe", recognize, methods=["POST"]),
                            WebSocketRoute("/stream", stream_recognition)],
                     lifespan=otel_logs.worker_lifespan("asr"))


async def recognize(route, audio, *, socket_path=SOCKET_PATH, transport=None):
    """Head client; only opaque route and one normalized PCM payload cross UDS."""
    try:
        route = asr_descriptor(route)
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


class RemoteASRStream:
    """Head-side one-input stream with bounded, nonblocking audio enqueue."""

    def __init__(self, route, on_partial, *, socket_path=SOCKET_PATH, connector=None):
        from omniduplex_native.volcengine_asr import streaming_model
        route = asr_descriptor(route)
        if not streaming_model(route["model_id"]):
            raise ValueError("Unsupported stream ASR route")
        self.route = route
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
                    await socket.send(json.dumps({"route": self.route}, separators=(",", ":")))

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
