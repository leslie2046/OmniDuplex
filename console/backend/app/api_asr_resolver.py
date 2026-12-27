"""Private ASR-only configuration lookup. No public or browser credentials."""
from .api_llm_resolver import resolver_router
from .asr_binding import managed_asr_config

PATH = "/internal/omniduplex/api-asr/resolve"


def asr_resolver_router(cfg, engine):
    return resolver_router(cfg, engine, path=PATH, lookup_config=managed_asr_config,
                           token=cfg.api_asr_resolve_token.get_secret_value(), kind="asr")
