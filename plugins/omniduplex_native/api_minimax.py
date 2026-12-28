"""MiniMax official Anthropic-compatible streaming Messages adapter.

The native stage contract is cumulative spoken text plus validated tool calls.
Thinking/signature blocks remain private continuation metadata.
"""
import asyncio
import json

import httpx

from omniduplex_native.llm_model_profiles import filter_sampling, required_max_tokens

from omniduplex_native.api_llm import ApiLLMError, ApiLLMTimeout, ApiLLMNetworkError, ApiLLMProtocolError, ApiLLMOutput, StreamDiagnostics, http_error, sse_data, bounded_sse_lines, provider_error, drain_terminal


def messages_payload(config, messages, tools, sampling):
    system = []
    turns = []

    def add(role, blocks):
        if not blocks:
            return
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"].extend(blocks)
        else:
            turns.append({"role": role, "content": blocks})

    for message in messages:
        role = message["role"]
        if role == "system":
            system.append(message["content"])
        elif role == "tool":
            add("user", [{"type": "tool_result", "tool_use_id": message["tool_call_id"],
                          "content": message["content"]}])
        elif role in ("user", "assistant"):
            if role == "assistant" and message.get("provider_blocks") is not None:
                # Exact ordered provider blocks, including opaque signatures.
                # Never reconstruct a thinking block from spoken text.
                blocks = message["provider_blocks"]
                if not isinstance(blocks, list):
                    raise ValueError
                add(role, list(blocks))
                continue
            blocks = []
            if message.get("content"):
                blocks.append({"type": "text", "text": message["content"]})
            for call in message.get("tool_calls") or []:
                function = call["function"]
                blocks.append({"type": "tool_use", "id": call["id"], "name": function["name"],
                               "input": json.loads(function["arguments"])})
            add(role, blocks)
        else:
            raise ValueError
    if not turns or turns[0]["role"] != "user":
        raise ValueError
    sampling = filter_sampling(config, sampling, ("max_tokens", "temperature", "top_p"))
    payload = {"model": config.model, "messages": turns, "stream": True,
               "max_tokens": sampling.get("max_tokens") or required_max_tokens(config, default=1024)}
    if system:
        payload["system"] = "\n\n".join(system)
    for key in ("temperature", "top_p"):
        if sampling.get(key) is not None:
            payload[key] = sampling[key]
    if tools:
        payload["tools"] = [
            {"name": t["function"]["name"],
             "description": t["function"].get("description", ""),
             "input_schema": t["function"].get("parameters") or {"type": "object", "properties": {}}}
            for t in tools
        ]
    if config.enable_thinking is not None:
        payload["thinking"] = {"type": "adaptive" if config.enable_thinking else "disabled"}
    if config.thinking_parameters:
        from omniduplex_native.llm_thinking_profiles import profile_for, wire_overrides
        payload.update(wire_overrides(profile_for(config.provider, config.model),
                                      dict(config.thinking_parameters), config.enable_thinking))
    return payload


async def stream_minimax(config, messages, *, tools=(), sampling=None, client=None, timing=None):
    owned = client is None
    client = client or httpx.AsyncClient(timeout=config.timeout, follow_redirects=False, trust_env=False)
    headers = {"Accept": "text/event-stream", "x-api-key": config.api_key,
               "anthropic-version": "2023-06-01"}
    text = ""
    blocks, fragments, opened = {}, {}, set()
    usage = {}
    stop_reason = None
    started = stopped = False
    diag = StreamDiagnostics(phase="request_validation")
    try:
        payload = messages_payload(config, messages, tools, sampling)
        diag.phase = "connect"
        async with asyncio.timeout(config.timeout):
            if timing is not None:timing.mark("http_start_ms")
            options={"extensions":{"trace":timing.trace}} if timing is not None else {}
            async with client.stream("POST", config.endpoint, headers=headers, json=payload,
                                     timeout=config.timeout,**options) as response:
                if timing is not None:timing.mark("http_headers_ms")
                diag.phase, diag.http_status = "http_status", response.status_code
                if response.status_code != 200:
                    raise await http_error(response)
                diag.phase = "sse_read"
                events=sse_data(bounded_sse_lines(response))
                async for data in events:
                    diag.phase = "sse_decode"
                    event = json.loads(data)
                    if isinstance(event, dict):
                        diag.first_sse = True
                        if timing is not None:timing.mark("first_sse_ms")
                    diag.phase = "sse_schema"
                    kind = event["type"]
                    if kind == "ping":
                        diag.phase = "sse_read"
                        continue
                    if kind == "error":
                        raise provider_error(event.get("error"))
                    if kind == "message_start":
                        if started or event["message"].get("content"):
                            raise ValueError
                        started = True
                        usage.update(event["message"].get("usage") or {})
                        diag.phase = "sse_read"
                        continue
                    if not started or stopped:
                        raise ValueError
                    if kind == "content_block_start":
                        index = event["index"]
                        block = dict(event["content_block"])
                        if (type(index) is not int or not 0 <= index < 128 or index in blocks
                                or stop_reason is not None):
                            raise ValueError
                        if block["type"] not in ("text", "thinking", "redacted_thinking", "tool_use"):
                            raise ValueError
                        blocks[index] = block
                        opened.add(index)
                        if block["type"] == "text":
                            value = block.get("text", "")
                            if not isinstance(value, str):
                                raise ValueError
                            if value:
                                text += value
                                diag.first_text = True
                                if timing is not None and value.strip():timing.mark("first_text_ms")
                                yield ApiLLMOutput(text=text)
                        elif block["type"] == "tool_use":
                            fragments[index] = ""
                    elif kind == "content_block_delta":
                        index = event["index"]
                        if type(index) is not int or index not in opened:
                            raise ValueError
                        block = blocks[index]
                        delta = event["delta"]
                        delta_type = delta["type"]
                        field = {("text", "text_delta"): "text",
                                 ("thinking", "thinking_delta"): "thinking",
                                 ("thinking", "signature_delta"): "signature",
                                 ("tool_use", "input_json_delta"): "partial_json"}.get(
                                     (block["type"], delta_type))
                        if field is None or not isinstance(delta[field], str):
                            raise ValueError
                        if field == "partial_json":
                            fragments[index] += delta[field]
                        else:
                            block[field] = block.get(field, "") + delta[field]
                            if field == "text" and delta[field]:
                                text += delta[field]
                                diag.first_text = True
                                if timing is not None and delta[field].strip():timing.mark("first_text_ms")
                                yield ApiLLMOutput(text=text)
                    elif kind == "content_block_stop":
                        index = event["index"]
                        if type(index) is not int or index not in opened:
                            raise ValueError
                        opened.remove(index)
                        if index in fragments and fragments[index]:
                            blocks[index]["input"] = json.loads(fragments[index])
                    elif kind == "message_delta":
                        if opened:
                            raise ValueError
                        reason = event["delta"].get("stop_reason")
                        if reason is not None:
                            if stop_reason is not None and reason != stop_reason:
                                raise ValueError
                            stop_reason = reason
                        usage.update(event.get("usage") or {})
                    elif kind == "message_stop":
                        if opened or stop_reason is None:
                            raise ValueError
                        stopped = True
                        if timing is not None:timing.mark("provider_terminal_ms")
                        if not owned:await drain_terminal(events,timing)
                        break
                    else:
                        raise ValueError
                    diag.phase = "sse_read"
        diag.phase = "terminal_validation"
        finish = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length",
                  "tool_use": "tool_calls"}.get(stop_reason)
        diag.terminal = finish or ("unsupported" if stop_reason is not None else None)
        if not stopped or finish is None:
            raise ApiLLMProtocolError("Remote LLM stream ended without a supported terminal reason")
        allowed = {t["function"]["name"] for t in tools}
        calls, ids = [], set()
        ordered = [blocks[i] for i in sorted(blocks)]
        for block in ordered:
            if block["type"] != "tool_use":
                continue
            identifier, name, arguments = block["id"], block["name"], block["input"]
            if (not isinstance(identifier, str) or not identifier or identifier in ids
                    or name not in allowed or not isinstance(arguments, dict) or len(calls) >= 32):
                raise ValueError
            ids.add(identifier)
            calls.append({"id": identifier, "name": name,
                          "arguments": json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))})
        if bool(calls) != (finish == "tool_calls"):
            raise ApiLLMProtocolError("Incomplete remote tool call stream")

        def count(key):
            value = usage.get(key)
            return value if config.include_usage and type(value) is int and value >= 0 else None

        yield ApiLLMOutput(text=text, tool_calls=tuple(calls), finish_reason=finish,
                           prompt_tokens=count("input_tokens"), completion_tokens=count("output_tokens"),
                           provider_blocks=ordered if calls else None,
                           reasoning_observed=any(
                               (block["type"] == "thinking" and isinstance(block.get("thinking"), str)
                                and bool(block["thinking"].strip())) or
                               (block["type"] == "redacted_thinking" and isinstance(block.get("data"), str)
                                and bool(block["data"])) for block in ordered))
    except ApiLLMError as exc:
        diag.attach(exc, exc)
        raise
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise diag.attach(ApiLLMTimeout("Remote LLM timeout"), exc) from None
    except (httpx.NetworkError, httpx.ProxyError) as exc:
        raise diag.attach(ApiLLMNetworkError("Remote LLM network failure"), exc) from None
    except (httpx.ProtocolError, httpx.DecodingError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise diag.attach(ApiLLMProtocolError("Remote LLM transport or protocol failure"), exc) from None
    except httpx.HTTPError as exc:
        raise diag.attach(ApiLLMError("Remote LLM transport or protocol failure"), exc) from None
    finally:
        if owned:
            await client.aclose()
