"""Fixed provider identities and official API roots.

Only the two self-hosted adapters accept administrator-configured custom URLs.
Provider identities, unlike display labels, select the native protocol adapter.
"""
from urllib.parse import urlsplit
import ipaddress
import re

from .asr_parameters import streaming_platforms
from omniduplex_native.qianwen_api import BEIJING_WORKSPACE, DASHSCOPE_ROOT, QIANWEN_ROOTS, audio_endpoint

PRESETS = {
    "siliconflow": ("硅基流动", ("siliconflow", "siliconcloud", "硅基流动"),
                    ("https://api.siliconflow.cn/v1", "https://api.siliconflow.com/v1")),
    "deepseek": ("DeepSeek", ("deepseek",),
                 ("https://api.deepseek.com", "https://api.deepseek.com/v1")),
    "xinference": ("Xinference", ("xinference",), ()),
    "vllm": ("vLLM", ("vllm",), ()),
    "qwen": ("千问", ("qwen", "千问", "通义千问", "dashscope", "阿里云百炼"),
             (DASHSCOPE_ROOT,
              "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
              *QIANWEN_ROOTS)),
    "minimax": ("MiniMax", ("minimax",),
                ("https://api.minimaxi.com/v1", "https://api.minimax.io/v1",
                 "https://api.minimaxi.com/anthropic", "https://api.minimax.io/anthropic")),
    "openai": ("OpenAI", ("openai",), ("https://api.openai.com/v1",)),
    "volcengine": ("火山引擎", ("volcengine", "火山引擎"), ("https://openspeech.bytedance.com",)),
    "xfyun": ("讯飞开放平台", ("xfyun", "讯飞开放平台"), ("https://cn-huabei-1.xf-yun.com",)),
}
TTS_ONLY_PRESETS = frozenset({"openai", "volcengine", "xfyun"})


def preset_id(name):
    value = name.strip().lower()
    return next((key for key, (_, aliases, _) in PRESETS.items() if value in aliases), None)


def qwen_catalog_root(root):
    # The official DashScope catalog uses the workspace-specific regional host
    # (or the US regional host). Keep credentials on the configured origin.
    if BEIJING_WORKSPACE.fullmatch(root) or re.fullmatch(
        r"https://ws-[a-z0-9-]{1,60}\.(?:ap-southeast-1|cn-hongkong|ap-northeast-1|eu-central-1)"
        r"\.maas\.aliyuncs\.com/compatible-mode/v1", root
    ) or root == "https://dashscope-us.aliyuncs.com/compatible-mode/v1":
        return root.removesuffix("/compatible-mode/v1")
    return None


def valid_root(preset, root):
    if preset not in PRESETS:
        return False
    roots = PRESETS[preset][2]
    if roots:
        return root in roots or (preset == "qwen" and qwen_catalog_root(root) is not None)
    try:
        target = urlsplit(root)
        if (target.scheme not in {"http", "https"} or not target.hostname
                or target.username is not None or target.query or target.fragment
                or target.port == 0 or target.hostname.endswith(".localhost")
                or any(ord(ch) < 33 or ord(ch) == 127 for ch in root)
                or "\\" in root):
            return False
        host = target.hostname.rstrip(".").lower()
        if host in {"metadata", "metadata.google.internal", "instance-data"}:
            return False
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
                return False
        except ValueError:
            pass
        return True
    except ValueError:
        return False


def compatible_origin(preset, root, kind, model_id):
    if preset != "qwen":
        return True
    if kind == "asr":
        platforms = streaming_platforms(model_id)
    elif kind == "tts":
        from omniduplex_native.api_tts_profile import catalog_model
        match = catalog_model(preset, model_id)
        platforms = match and match[1].get("platforms")
    else:
        return True
    return not platforms or audio_endpoint(root, platforms) is not None


def configured(provider, model=None):
    # A model override is sufficient for that model, not provider-wide discovery.
    return (provider.preset_id in PRESETS and provider.connection_ref is None
            and valid_root(provider.preset_id, provider.base_url)
            and (model is None or provider.preset_id != "qwen"
                 or compatible_origin(provider.preset_id, provider.base_url, model.kind, model.model_id))
            and (not PRESETS[provider.preset_id][2] or bool(provider.credential_ciphertext)
                 or (model is not None and bool(model.credential_ciphertext))))
