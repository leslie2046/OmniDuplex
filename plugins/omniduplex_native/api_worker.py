"""CPU-only worker for the API LLM stage and its private streaming transport."""
import argparse
from contextlib import aclosing
from dataclasses import asdict, dataclass
import asyncio
import json
import logging
import os
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.requests import ClientDisconnect

from omniduplex_native.api_capacity import Admission, DEFAULT_CAPACITY, capacity_from_env
from omniduplex_native.api_worker_metrics import worker_lifespan
from omniduplex_native.api_request_metrics import RequestMetrics
from omniduplex_native.api_rpc_trace import trace_head_stream, finish_span
from omniduplex_native.api_llm import ApiLLMError, ApiLLMTimeout, ApiLLMOutput, stream_chat
from omniduplex_native.api_routes import RouteCatalog, catalog_from_env
from omniduplex_native.api_managed_routes import managed_route, resolver_from_env

SOCKET_PATH = "/run/omniduplex-api/worker/stage.sock"
INTERNAL_URL = "http://llm-api"
MAX_REQUEST_BYTES = 8 * 1024 * 1024
MAX_CONCURRENT = DEFAULT_CAPACITY
logger = logging.getLogger("uvicorn.error")


@dataclass(frozen=True)
class WorkerEndpoint:
    socket_path: str
    timeout: float


def create_app(config, provider_stream=stream_chat, *, resolver=None, max_concurrent=None):
    capacity = Admission(MAX_CONCURRENT if max_concurrent is None else max_concurrent)
    metrics = RequestMetrics()
    async def health(request):
        return Response(status_code=204)

    async def status(request):
        return JSONResponse(capacity.snapshot(), headers={"Cache-Control": "no-store"})

    async def generate(request):
        span = metrics.tracing.start("llm", request.headers.getlist("traceparent"))
        if not capacity.try_acquire():
            finish_span(span, "capacity_exhausted")
            return Response(status_code=503)
        observation = metrics.begin(span=span)
        outcome = "cancelled"
        try:
            with observation.phase("request_parse"):
                async with asyncio.timeout(5):
                    raw = bytearray()
                    async for chunk in request.stream():
                        if len(raw) + len(chunk) > MAX_REQUEST_BYTES:
                            raise OverflowError("API LLM request too large")
                        raw.extend(chunk)
                    data = json.loads(raw)
                    if (not isinstance(data, dict) or set(data) - {"messages", "tools", "sampling", "route"}
                            or not isinstance(data.get("messages"), list) or not data["messages"]
                            or not all(isinstance(m, dict) and m.get("role") in
                                       ("system", "user", "assistant", "tool") for m in data["messages"])
                            or not isinstance(data.get("tools"), list) or len(data["tools"]) > 32
                            or not all(isinstance(t, dict) for t in data["tools"])
                            or (data.get("sampling") is not None and not isinstance(data["sampling"], dict))):
                        raise ValueError
                    messages, tools, sampling = data["messages"], data["tools"], data.get("sampling")
        except OverflowError:
            capacity.release()
            observation.finish("too_large")
            return Response(status_code=413)
        except (ClientDisconnect, TimeoutError, ValueError, TypeError, KeyError, RecursionError) as exc:
            capacity.release()
            observation.finish("cancelled" if isinstance(exc, ClientDisconnect) else
                               "timeout" if isinstance(exc, TimeoutError) else "invalid")
            return Response(status_code=400)
        except BaseException as exc:
            capacity.release()
            observation.finish("cancelled" if isinstance(exc, asyncio.CancelledError) else "failed")
            raise

        async def events():
            nonlocal outcome
            previous_text = ""
            try:
                with observation.phase("route_resolve"):
                    route = data.get("route")
                    if resolver is not None and managed_route(route):
                        selected = await resolver.select(route)
                    elif isinstance(config, RouteCatalog):
                        selected = config.select(route)
                    elif config is None:
                        raise ApiLLMError("Managed API route required")
                    elif "route" in data:
                        raise ApiLLMError("Shared API route unavailable on fixed worker")
                    else:
                        selected = config
                with observation.phase("provider_total"):
                    async with aclosing(provider_stream(selected, messages, tools=tools, sampling=sampling)) as stream:
                        async for output in stream:
                            event = asdict(output)
                            event["text"] = output.text[len(previous_text):]
                            previous_text = output.text
                            if event["text"]:
                                observation.visible_text()
                            if output.finish_reason is not None:
                                outcome = "success"
                            yield json.dumps(event, ensure_ascii=False) + "\n"
                            if output.finish_reason is not None:
                                return
                raise ApiLLMError("Remote LLM stream ended without completion")
            except ApiLLMError as exc:
                outcome = getattr(exc, "outcome", "failed")
                logger.warning("Stage 2 provider request failed (tools=%d, last_role=%s): %s",
                               len(tools), messages[-1]["role"], exc)
                yield json.dumps({"error": str(exc)}) + "\n"
            except Exception:
                outcome = "failed"
                yield json.dumps({"error": "Remote LLM request failed"}) + "\n"

        class OwnedResponse(StreamingResponse):
            async def __call__(self, scope, receive, send):
                try:
                    await super().__call__(scope, receive, send)
                finally:
                    try:
                        await self.body_iterator.aclose()
                    finally:
                        capacity.release()
                        observation.finish(outcome)

        return OwnedResponse(events(), media_type="application/x-ndjson")

    return Starlette(routes=[Route("/health", health), Route("/status", status), Route("/generate", generate, methods=["POST"])],
                     lifespan=worker_lifespan("llm", capacity, metrics))


@trace_head_stream("llm")
async def stream_worker(endpoint, messages, *, tools=(), sampling=None, route=None, _trace_headers=None):
    payload = {"messages": messages, "tools": list(tools), "sampling": sampling}
    if route is not None:
        payload["route"] = route
    text = ""
    # Allow the worker to report its own provider timeout before the socket read expires.
    timeout = httpx.Timeout(endpoint.timeout + 5, connect=3)
    try:
        async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=endpoint.socket_path),
                                     base_url=INTERNAL_URL, timeout=timeout,
                                     trust_env=False, follow_redirects=False) as client:
            async with client.stream("POST", "/generate", json=payload, headers=_trace_headers) as response:
                if response.status_code == 503:
                    raise ApiLLMError("API LLM worker capacity exhausted")
                if response.status_code == 413:
                    raise ApiLLMError("API LLM worker request too large")
                if response.status_code == 400:
                    raise ApiLLMError("API LLM worker rejected invalid request")
                response.raise_for_status()
                async for line in response.aiter_lines():
                    event = json.loads(line)
                    if "error" in event:
                        raise ApiLLMError(event["error"])
                    text += event["text"]
                    event["text"] = text
                    event["tool_calls"] = tuple(event["tool_calls"])
                    output = ApiLLMOutput(**event)
                    yield output
                    if output.finish_reason is not None:
                        return
    except httpx.TimeoutException:
        raise ApiLLMTimeout("API LLM worker timeout") from None
    except (httpx.HTTPError, ValueError, KeyError, TypeError, RecursionError):
        raise ApiLLMError("API LLM worker unavailable or stream interrupted") from None
    raise ApiLLMError("API LLM worker stream ended without completion")


def check_worker(socket_path=SOCKET_PATH):
    with httpx.Client(transport=httpx.HTTPTransport(uds=socket_path), timeout=2) as client:
        client.get(INTERNAL_URL + "/health").raise_for_status()


def worker_status(socket_path=SOCKET_PATH):
    with httpx.Client(transport=httpx.HTTPTransport(uds=socket_path), timeout=2,
                      trust_env=False, follow_redirects=False) as client:
        response = client.get(INTERNAL_URL + "/status")
        response.raise_for_status()
        return response.json()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--deploy-config", type=Path)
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
            raise SystemExit("API LLM worker is not ready") from None
        return
    if args.deploy_config is None:
        parser.error("--deploy-config is required to run the worker")
    import uvicorn
    import yaml
    from omniduplex_native.api_profile import api_stage, config_from_env
    try:
        _, spec = api_stage(yaml.safe_load(args.deploy_config.read_text()))
        resolver = resolver_from_env(spec)
        if os.environ.get("OMNIDUPLEX_SHARED_LLM") == "1" and resolver is None:
            raise ValueError("Shared cascade requires a managed LLM resolver")
        config = catalog_from_env(spec) or (None if resolver is not None else config_from_env(spec))
        if resolver is not None and isinstance(config, RouteCatalog):
            if any(managed_route({"route": alias}) for alias in config.entries):
                raise ValueError("Static catalog uses reserved managed route identity")
    except (ValueError, KeyError, TypeError):
        raise SystemExit("Invalid API LLM worker profile or credentials") from None
    directory = Path(SOCKET_PATH).parent
    directory.mkdir(mode=0o700, exist_ok=True)
    try:
        max_concurrent = capacity_from_env("OMNI_LLM_API_MAX_CONCURRENT")
    except ValueError:
        raise SystemExit("Invalid OMNI_LLM_API_MAX_CONCURRENT") from None
    uvicorn.run(create_app(config, resolver=resolver, max_concurrent=max_concurrent), uds=SOCKET_PATH, access_log=False, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
