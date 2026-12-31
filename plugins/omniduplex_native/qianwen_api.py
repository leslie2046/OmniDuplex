"""Same-origin speech endpoints shared by the Console and Native workers."""
import re

from websockets.asyncio.client import connect

# https://platform.qianwenai.com/docs/developer-guides/getting-started/regions
# https://help.aliyun.com/zh/model-studio/regions
QIANWEN_ROOTS = (
    "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1",
    "https://maas.qianwenaiapi.com/compatible-mode/v1",
)
DASHSCOPE_ROOT = "https://dashscope.aliyuncs.com/compatible-mode/v1"
# Default workspaces can use llm- IDs. Keep the DNS label within 63 characters.
BEIJING_WORKSPACE = re.compile(
    r"https://(?:ws-[a-z0-9-]{1,60}|llm-[a-z0-9-]{1,59})\.cn-beijing\.maas\.aliyuncs\.com/compatible-mode/v1"
)
PLATFORMS = {"qianwen_beijing", "bailian_beijing", "dashscope_beijing_legacy"}
WS_PATH = "/api-ws/v1/inference"


def validate_platforms(platforms):
    if (not isinstance(platforms, list) or not platforms
            or not all(isinstance(name, str) and name in PLATFORMS for name in platforms)
            or len(set(platforms)) != len(platforms)):
        raise ValueError("Invalid Qwen Audio platforms")


def audio_endpoint(root, platforms):
    """Never substitute another region, workspace, or provider for an authorized root."""
    if root in QIANWEN_ROOTS:
        platform = "qianwen_beijing"
    elif root == DASHSCOPE_ROOT:
        platform = "dashscope_beijing_legacy"
    elif isinstance(root, str) and BEIJING_WORKSPACE.fullmatch(root):
        platform = "bailian_beijing"
    else:
        return None
    if platform not in platforms:
        return None
    host = root.removeprefix("https://").removesuffix("/compatible-mode/v1")
    return f"wss://{host}{WS_PATH}"


def valid_audio_endpoint(endpoint, platforms):
    if not isinstance(endpoint, str) or not endpoint.startswith("wss://") or not endpoint.endswith(WS_PATH):
        return False
    host = endpoint.removeprefix("wss://").removesuffix(WS_PATH)
    return audio_endpoint(f"https://{host}/compatible-mode/v1", platforms) == endpoint


class AudioConnect(connect):
    """Never forward the authenticated WebSocket handshake to a redirect target."""

    def process_redirect(self, exc):
        return exc
