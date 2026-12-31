"""Qianwen AI Platform China speech endpoints, independent of Alibaba Cloud credentials."""

# https://platform.qianwenai.com/docs/developer-guides/getting-started/regions
# The existing regionless Qianwen hostname is an alias for Beijing. Always
# keep the configured origin, even when both hosts refer to the same region.
BEIJING_ENDPOINTS = {
    f"https://{host}/compatible-mode/v1": f"wss://{host}/api-ws/v1/inference"
    for host in ("cn-beijing.maas.qianwenaiapi.com", "maas.qianwenaiapi.com")
}
