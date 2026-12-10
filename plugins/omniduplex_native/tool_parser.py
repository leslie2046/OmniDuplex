"""Adapter from vLLM's official tool parser to the native Duplex tool ledger."""
import hashlib
import json
from vllm.entrypoints.openai.chat_completion.protocol import ChatCompletionRequest
from vllm.tool_parsers import ToolParserManager


def parser_name_for_model(model, architecture, override=None):
    if override:
        return override
    # Qwen3 uses JSON/Hermes tags; Qwen3.5 uses the Qwen XML tool template.
    arch = str(architecture or "").lower()
    name = str(model or "").lower()
    if "qwen3_5" in arch or "qwen3.5" in name:
        return "qwen3_xml"
    if "qwen3" in arch or "qwen3" in name:
        return "qwen3_json"
    return None


def extract_native_calls(text, request_id, tools, tokenizer, parser_name):
    if not tools:
        return []
    if not parser_name or tokenizer is None:
        raise ValueError("No native tool parser configured for this LLM")
    request = ChatCompletionRequest(messages=[], tools=tools, tool_choice="auto")
    parser = ToolParserManager.get_tool_parser(parser_name)(tokenizer, request.tools)
    parsed = parser.extract_tool_calls(text, request=request)
    names = {tool["function"]["name"] for tool in tools}
    result = []
    for index, call in enumerate(parsed.tool_calls if parsed.tools_called else []):
        name, arguments = call.function.name, call.function.arguments
        if name not in names:
            continue
        try:
            args = json.loads(arguments)
        except (TypeError, ValueError):
            continue
        if not isinstance(args, dict):
            continue
        # Stable IDs preserve the existing native response ledger identity.
        digest = hashlib.sha256(f"{request_id}:{index}".encode()).hexdigest()[:24]
        result.append({"call_id": "call_" + digest, "name": name,
                       "arguments": json.dumps(args, ensure_ascii=False)})
    return result
