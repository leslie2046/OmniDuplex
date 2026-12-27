"""Shared bounded deployment policy for private resolver configuration caching."""
import os
import re

TTL_ENV = "OMNI_API_RESOLVER_CACHE_TTL_S"
DEFAULT_TTL_SECONDS = 600
MAX_TTL_SECONDS = 3600
LEGACY_TTL_SECONDS = 60
TTL_HEADER = "X-OD-Resolver-TTL-S"


def parse_cache_ttl(value):
    if value is None:
        return DEFAULT_TTL_SECONDS
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,4}", value):
        raise ValueError(f"{TTL_ENV} must be an integer from 0 to {MAX_TTL_SECONDS}")
    ttl = int(value)
    if ttl > MAX_TTL_SECONDS:
        raise ValueError(f"{TTL_ENV} must be an integer from 0 to {MAX_TTL_SECONDS}")
    return ttl


def cache_ttl_from_env():
    return parse_cache_ttl(os.environ.get(TTL_ENV))


def authority_ttl(headers):
    """A legacy proof had a fixed 60s lifetime; malformed hints disable storage."""
    if not headers:
        return LEGACY_TTL_SECONDS
    if len(headers) != 1:
        return 0
    try:
        return parse_cache_ttl(headers[0])
    except ValueError:
        return 0
