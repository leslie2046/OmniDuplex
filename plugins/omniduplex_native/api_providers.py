"""Deployment-selected adapters for the providers' own documented APIs.

References (API LLM is text/function calling only):
- https://docs.siliconflow.cn/cn/api-reference/chat-completions/chat-completions
- https://api-docs.deepseek.com/api/create-chat-completion/
- https://api-docs.deepseek.com/guides/thinking_mode/
- https://inference.readthedocs.io/en/stable/user_guide/client_api.html
- https://inference.readthedocs.io/en/latest/models/model_abilities/chat.html
- https://docs.vllm.ai/en/stable/serving/online_serving/openai_compatible_server/
- https://www.alibabacloud.com/help/zh/model-studio/qwen-api-via-openai-chat-completions
- https://platform.minimaxi.com/docs/api-reference/text-anthropic-api
"""
from urllib.parse import urlsplit

from omniduplex_native.llm_model_profiles import filter_sampling

DEFAULT_URLS = {
    "siliconflow": "https://api.siliconflow.cn/v1",
    "deepseek": "https://api.deepseek.com",
    "xinference": "http://127.0.0.1:9997/v1",
    "vllm": "http://127.0.0.1:8000/v1",
    "qwen": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "minimax": "https://api.minimaxi.com/anthropic",
}
CLOUD_PROVIDERS = frozenset(("siliconflow", "deepseek", "qwen", "minimax"))
PROVIDERS = frozenset((*DEFAULT_URLS, "openai"))
COMMON_SAMPLING = ("temperature", "top_p", "max_tokens", "presence_penalty", "frequency_penalty")


def provider_url(provider, base_url):
    if provider not in PROVIDERS:
        raise ValueError("Unknown API LLM provider")
    root = (base_url or DEFAULT_URLS.get(provider, "")).rstrip("/")
    url = urlsplit(root)
    # Console's existing catalog uses MiniMax's OpenAI URL. Translate only
    # the two exact official HTTPS API roots, never guess a custom proxy path.
    if provider == "minimax" and root in (
            "https://api.minimaxi.com/v1", "https://api.minimax.io/v1"):
        root = root[:-3] + "/anthropic"
    return root


def chat_payload(config, messages, tools, sampling):
    if config.provider == "minimax":
        raise ValueError("MiniMax uses the Messages API")
    payload = {"model": config.model, "messages": messages, "stream": True}
    # SiliconFlow's official chat schema does not advertise stream_options.
    # Read any reported usage without requiring an undocumented request field.
    if config.include_usage and config.provider != "siliconflow":
        payload["stream_options"] = {"include_usage": True}
    if tools:
        payload["tools"] = list(tools)
    keys = COMMON_SAMPLING
    if config.provider == "siliconflow":
        keys = tuple(k for k in keys if k != "presence_penalty")
    payload.update(filter_sampling(config, sampling, keys))
    thinking = config.enable_thinking
    if config.provider == "deepseek":
        # DeepSeek thinking + tools requires full reasoning replay across
        # ordinary historical turns, not only the current tool exchange.
        # Native committed history stores spoken text, so use non-thinking
        # mode by default and fail closed for an unsupported combination.
        thinking = False if thinking is None else thinking
        if thinking and tools:
            raise ValueError("DeepSeek thinking with tools requires full history replay")
        payload["thinking"] = {"type": "enabled" if thinking else "disabled"}
        if thinking:
            for key in ("temperature", "presence_penalty", "frequency_penalty"):
                payload.pop(key, None)
    elif thinking is not None:
        if config.provider in ("siliconflow", "qwen", "xinference"):
            payload["enable_thinking"] = thinking
        elif config.provider == "vllm":
            payload["chat_template_kwargs"] = {"enable_thinking": thinking}
        else:
            raise ValueError("Thinking override is unsupported for this provider")
    if config.thinking_parameters:
        from omniduplex_native.llm_thinking_profiles import profile_for, wire_overrides
        payload.update(wire_overrides(profile_for(config.provider, config.model),
                                      dict(config.thinking_parameters), config.enable_thinking))
    return payload
