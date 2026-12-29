"""CPU-only worker for the API LLM stage and its private streaming transport."""
import argparse
from contextlib import aclosing, asynccontextmanager, nullcontext
from dataclasses import asdict, dataclass
import asyncio
import json
import logging
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.requests import ClientDisconnect

from omniduplex_native import otel_logs
from omniduplex_native.provider_observation import ProviderObservation
from omniduplex_native.api_capacity import Admission, DEFAULT_CAPACITY, capacity_from_env
from omniduplex_native.api_request_metrics import RequestMetrics
from omniduplex_native.api_llm import ApiLLMError, ApiLLMTimeout, ApiLLMOutput, stream_chat
from omniduplex_native.api_managed_routes import ManagedResolver, managed_route, resolver_from_env
from omniduplex_native.api_llm_http_pool import LLMHTTPPool
from omniduplex_native.api_llm_timing import Timing, HEADER, CURRENT
from omniduplex_native.llm_thinking_profiles import validate_claim, apply_thinking
from omniduplex_native.api_routes import LLM_THINKING_CLAIM

SOCKET_PATH = "/run/omniduplex-api/worker/stage.sock"
INTERNAL_URL = "http://llm-api"
MAX_REQUEST_BYTES = 8 * 1024 * 1024
MAX_CONCURRENT = DEFAULT_CAPACITY
logger = logging.getLogger("uvicorn.error")


@dataclass(frozen=True)
class WorkerEndpoint:
    socket_path: str
    timeout: float


def create_app(resolver, provider_stream=stream_chat, *, max_concurrent=None):
    capacity = Admission(MAX_CONCURRENT if max_concurrent is None else max_concurrent)
    from omniduplex_native.inference_capacity import report_loaded
    report_loaded(capacity.limit, "worker")
    metrics = RequestMetrics("llm")

    @asynccontextmanager
    async def lifespan(app):
        async with otel_logs.worker_lifespan("llm")(app):
            async with (resolver.lifespan() if isinstance(resolver, ManagedResolver) else nullcontext(resolver)) as active:
                app.state.resolver = active
                async with LLMHTTPPool(capacity.limit).lifespan() as pool:
                    app.state.provider_pool=pool
                    yield

    async def health(request):
        return Response(status_code=204)

    async def status(request):
        return JSONResponse(capacity.snapshot(), headers={"Cache-Control": "no-store"})

    async def generate(request):
        if not capacity.try_acquire():
            otel_logs.emit("llm", "worker.capacity_rejected")
            return Response(status_code=503)
        observation = metrics.begin()
        timing=Timing("worker",request.headers.get(HEADER))
        pool=getattr(request.app.state,"provider_pool",None)
        def finish_metrics(outcome):
            observation.finish(outcome)
            timing.finish(outcome)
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
                    if (not isinstance(data, dict) or set(data) - {"messages", "tools", "sampling", "route", LLM_THINKING_CLAIM}
                            or not isinstance(data.get("messages"), list) or not data["messages"]
                            or not all(isinstance(m, dict) and m.get("role") in
                                       ("system", "user", "assistant", "tool") for m in data["messages"])
                            or not isinstance(data.get("tools"), list) or len(data["tools"]) > 32
                            or not all(isinstance(t, dict) for t in data["tools"])
                            or (data.get("sampling") is not None and not isinstance(data["sampling"], dict))):
                        raise ValueError
                    thinking = validate_claim(data.get(LLM_THINKING_CLAIM, {}))
                    messages, tools, sampling = data["messages"], data["tools"], data.get("sampling")
            timing.mark("request_parse_end_ms")
        except OverflowError:
            capacity.release()
            finish_metrics("too_large")
            return Response(status_code=413)
        except (ClientDisconnect, TimeoutError, ValueError, TypeError, KeyError, RecursionError) as exc:
            capacity.release()
            finish_metrics("cancelled" if isinstance(exc, ClientDisconnect) else
                               "timeout" if isinstance(exc, TimeoutError) else "invalid")
            return Response(status_code=400)
        except BaseException as exc:
            capacity.release()
            finish_metrics("cancelled" if isinstance(exc, asyncio.CancelledError) else "failed")
            raise

        async def events():
            nonlocal outcome
            previous_text = ""
            telemetry = None
            ticket=None
            try:
                with observation.phase("route_resolve"):
                    route = data.get("route")
                    if not managed_route(route):
                        raise ApiLLMError("Managed API route required")
                    timing.mark("resolver_start_ms")
                    if pool is not None:ticket=pool.begin(route)
                    token=CURRENT.set(timing)
                    try:
                        selected = await getattr(request.app.state, "resolver", resolver).select(route)
                    except Exception:
                        if pool is not None:await pool.invalidate(route)
                        raise
                    finally:
                        CURRENT.reset(token)
                        timing.mark("resolver_end_ms")
                selected = apply_thinking(selected, thinking)
                telemetry = ProviderObservation("llm", selected, "http",
                                                private_inputs=(m.get("content") for m in messages if m.get("role") in ("system", "user", "tool")))
                telemetry.ref=timing.ref
                telemetry.start()
                with observation.phase("provider_total"):
                    # The injected test/alternate provider stream keeps its
                    # original interface; real adapters share the managed pool.
                    async with provider_lease(pool if provider_stream is stream_chat else None,
                                               route,selected,timing,ticket) as client, aclosing(
                        provider_stream(selected,messages,tools=tools,sampling=sampling,
                                        **({"client":client,"timing":timing} if provider_stream is stream_chat else {}))
                    ) as stream:
                        async for output in stream:
                            event = asdict(output)
                            event["text"] = output.text[len(previous_text):]
                            previous_text = output.text
                            if event["text"]:
                                observation.visible_text()
                            if output.finish_reason is not None:
                                telemetry.result("final", text=output.text)
                                if output.tool_calls:
                                    telemetry.result("tool_calls")  # no tool IDs, arguments or reasoning
                                outcome = "success"
                            elif event["text"]:
                                telemetry.partial(output.text)
                            yield json.dumps(event, ensure_ascii=False) + "\n"
                            if output.finish_reason is not None:
                                return
                raise ApiLLMError("Remote LLM stream ended without completion")
            except ApiLLMError as exc:
                outcome = getattr(exc, "outcome", "failed")
                fields = getattr(exc, "diagnostics", ("worker", None, None, None, "none", type(exc).__name__))
                if telemetry is not None:
                    telemetry.exception(exc, phase="provider_stream", outcome=outcome)
                last_role = messages[-1]["role"]
                if last_role not in ("assistant", "user", "tool", "system"):
                    last_role = "unknown"
                logger.warning(
                    "Stage 2 provider request failed outcome=%s tools=%d last_role=%s "
                    "phase=%s http_status=%s first_sse=%s first_text=%s terminal=%s exception_class=%s",
                    outcome, len(tools), last_role, *fields,
                )
                yield json.dumps({"error": str(exc)}) + "\n"
            except Exception as exc:
                outcome = "failed"
                if telemetry is not None:
                    telemetry.exception(exc, phase="provider_stream")
                yield json.dumps({"error": "Remote LLM request failed"}) + "\n"
            finally:
                if pool is not None:pool.release_ticket(ticket)
                if telemetry is not None:
                    telemetry.finish(outcome)

        class OwnedResponse(StreamingResponse):
            async def __call__(self, scope, receive, send):
                try:
                    await super().__call__(scope, receive, send)
                finally:
                    try:
                        await self.body_iterator.aclose()
                    finally:
                        capacity.release()
                        finish_metrics(outcome)

        return OwnedResponse(events(), media_type="application/x-ndjson")

    from omniduplex_native.api_resolver_prewarm import WarmupEndpoint, route_input
    from omniduplex_native.api_routes import route_descriptor
    from dataclasses import replace
    warm = WarmupEndpoint(lambda app: getattr(app.state.resolver, "cache", None),
        lambda app, route, _voice, temporary: replace(app.state.resolver, cache=temporary).select(route), route_input(route_descriptor))
    return Starlette(routes=[Route("/resolver/prewarm", warm.endpoint, methods=["POST"]),
                            Route("/health", health), Route("/status", status), Route("/generate", generate, methods=["POST"])],
                     lifespan=lifespan)


@asynccontextmanager
async def provider_lease(pool,route,selected,timing,ticket=None):
    if pool is None:
        yield None
        return
    timing.mark("pool_start_ms")
    async with pool.lease(route,selected,ticket) as client:
        timing.mark("pool_end_ms")
        yield client


async def stream_worker(endpoint, messages, *, tools=(), sampling=None, route=None, timing=None, llm_thinking_parameters=None):
    payload = {"messages": messages, "tools": list(tools), "sampling": sampling}
    if route is not None:
        payload["route"] = route
    if llm_thinking_parameters is not None:
        payload[LLM_THINKING_CLAIM] = validate_claim(llm_thinking_parameters)
    text = ""
    # Allow the worker to report its own provider timeout before the socket read expires.
    timeout = httpx.Timeout(endpoint.timeout + 5, connect=3)
    outcome="failed"
    try:
        if timing is not None:timing.mark("head_rpc_start_ms")
        async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=endpoint.socket_path),
                                     base_url=INTERNAL_URL, timeout=timeout,
                                     trust_env=False, follow_redirects=False) as client:
            options={"headers":{HEADER:timing.ref},"extensions":{"trace":timing.head_trace}} if timing is not None else {}
            async with client.stream("POST", "/generate", json=payload,**options) as response:
                if timing is not None:timing.mark("head_headers_ms")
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
                    if event.get("api_reasoning_display") is not None:
                        from omniduplex_native.reasoning_display import private_event
                        validated = private_event(event["api_reasoning_display"])
                        if validated is None or event.get("finish_reason") is not None:
                            raise ApiLLMError("Invalid reasoning display event")
                        event["api_reasoning_display"] = validated
                    output = ApiLLMOutput(**event)
                    if timing is not None and output.text.strip():timing.mark("head_first_text_ms")
                    if output.finish_reason is not None:
                        outcome="success"
                        if timing is not None:timing.mark("head_terminal_ms")
                    yield output
                    if output.finish_reason is not None:
                        return
    except (asyncio.CancelledError,GeneratorExit):
        if outcome!="success":outcome="cancelled"
        raise
    except httpx.TimeoutException:
        outcome="timeout"
        raise ApiLLMTimeout("API LLM worker timeout") from None
    except (httpx.HTTPError, ValueError, KeyError, TypeError, RecursionError):
        raise ApiLLMError("API LLM worker unavailable or stream interrupted") from None
    finally:
        if timing is not None:timing.rpc_finished(outcome)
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
    from omniduplex_native.api_profile import api_stage
    try:
        _, spec = api_stage(yaml.safe_load(args.deploy_config.read_text()))
        resolver = resolver_from_env(spec)
    except (ValueError, KeyError, TypeError):
        raise SystemExit("Invalid API LLM worker profile or Console resolver configuration") from None
    directory = Path(SOCKET_PATH).parent
    directory.mkdir(mode=0o700, exist_ok=True)
    try:
        max_concurrent = capacity_from_env("OMNI_LLM_API_MAX_CONCURRENT")
    except ValueError:
        raise SystemExit("Invalid OMNI_LLM_API_MAX_CONCURRENT") from None
    uvicorn.run(create_app(resolver, max_concurrent=max_concurrent), uds=SOCKET_PATH, access_log=False, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
