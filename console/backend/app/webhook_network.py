"""Managed destination safety. Pin every dispatch to a validated public IP.

Legacy deployment-owned destinations keep their administrator-controlled
network policy; managed UI targets cannot access internal networks.
"""
import asyncio
import ipaddress
import socket

import httpx


class UnsafeWebhookTarget(ValueError):
    pass


class WebhookResolutionError(Exception):
    """Temporary resolution failure; no socket was opened."""


def public_address(value):
    try:
        ip = ipaddress.ip_address(value)
        if isinstance(ip, ipaddress.IPv6Address) and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96") or ip in ipaddress.ip_network("64:ff9b:1::/48")):
            raise UnsafeWebhookTarget
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified or ip.is_loopback:
            raise UnsafeWebhookTarget
        return str(ip)
    except ValueError:
        raise UnsafeWebhookTarget("unsafe_webhook_target") from None


def validate_url(endpoint):
    try:
        url = httpx.URL(endpoint)
        if url.scheme != "https" or not url.host or (url.port is not None and not 1 <= url.port <= 65535) or url.username or url.password or url.fragment:
            raise ValueError
        # No single-label, trailing dot/scope or literal-IP shortcuts. A DNS
        # name must still resolve entirely to valid public addresses at send.
        host = url.host
        if "." not in host or host.endswith(".") or "%" in host:
            raise ValueError
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return url
        raise ValueError
    except (ValueError,httpx.InvalidURL):
        raise UnsafeWebhookTarget("unsafe_webhook_target") from None


async def pinned_url(url):
    original = validate_url(str(url))
    dns_host=original.raw_host.decode("ascii")
    try:
        answers = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(
            dns_host, original.port or 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP), timeout=5)
        ips = sorted({public_address(answer[4][0]) for answer in answers})
    except (OSError, TimeoutError):
        raise WebhookResolutionError("webhook_dns_unavailable") from None
    except ValueError:
        raise UnsafeWebhookTarget("unsafe_webhook_target") from None
    if not ips:
        raise UnsafeWebhookTarget("unsafe_webhook_target")
    return original.copy_with(host=ips[0]), dns_host
