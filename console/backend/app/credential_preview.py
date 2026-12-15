"""Display-only previews. Never return a decrypted connection or key."""
import re
from urllib.parse import parse_qsl, unquote, urlsplit

_MASK = re.compile(r"\*{6,}")
_PUBLIC_QUERY_NAMES = {"token", "key", "api_key", "apikey", "access_token", "ak", "auth", "signature"}


def contains_mask(value):
    return bool(_MASK.search(unquote(value)))


def endpoint_preview(value):
    target = urlsplit(value)
    # Query names are not necessarily public either. Only expose a known safe vocabulary.
    names = [key.lower() if key.lower() in _PUBLIC_QUERY_NAMES else "******"
             for key, _ in parse_qsl(target.query, keep_blank_values=True)]
    query = "?" + "&".join(name + "=********" for name in names[:12]) if names else ""
    if target.query and not names:
        query = "?******=********"
    return f"{target.scheme}://{target.netloc}" + ("/******" if target.path not in ("", "/") else "") + query


def authorization_preview(value):
    if not value:
        return ""
    scheme = value.split(" ", 1)[0].lower()
    return {"bearer": "Bearer ", "basic": "Basic "}.get(scheme, "") + "********"


def key_preview(value):
    if not value:
        return ""
    # Do not expose short keys, or arbitrary token prefixes.
    return ("sk-" if value.startswith("sk-") and len(value) >= 12 else "") + "********" + (
        value[-4:] if len(value) >= 12 else "")
