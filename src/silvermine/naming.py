"""Slug and identifier generation, canonical URL normalization.

Conventions (SPEC.md "Naming Conventions"):
- sessions:  <utc-start>--<session-slug>--<run-suffix>
- keywords:  <phrase-slug>--<phrase-hash>
- documents: <url-slug>--<url-hash>
"""

import hashlib
import re
import secrets
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

_SLUG_MAX = 48
_URL_SLUG_MAX = 80
_HEX_LEN = 16


def slugify(text: str, limit: int = _SLUG_MAX) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
    return slug[:limit].rstrip("-")


def _hash16(value: str) -> str:
    """First 16 lowercase hex characters of the SHA-256 of `value`."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:_HEX_LEN]


def session_id(label: str, started_at: datetime) -> str:
    utc_start = started_at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{utc_start}--{slugify(label)}--{secrets.token_hex(4)}"


def keyword_id(phrase: str) -> str:
    trimmed = phrase.strip()
    return f"{slugify(trimmed)}--{_hash16(trimmed)}"


def _resolve_path(path: str) -> str:
    """RFC 3986 dot-segment resolution: empty segments are preserved,
    '.'/'..' are removed, '..' at the root resolves in place."""
    if not path:
        return ""
    segments = path.split("/")
    out: list[str] = []
    for i, segment in enumerate(segments):
        if segment == ".":
            if i == len(segments) - 1:
                out.append("")
            continue
        if segment == "..":
            if len(out) > 1:
                out.pop()
            if i == len(segments) - 1:
                out.append("")
            continue
        out.append(segment)
    return "/".join(out)


def canonicalize_url(url: str) -> str:
    """Trim, lowercase scheme/host, drop fragment and default ports,
    resolve '.'/'..' path segments; keep query parameters exactly."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"unsupported URL scheme: {url!r}")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URL credentials are not allowed")
    try:
        port = parts.port
    except ValueError as e:
        raise ValueError(f"invalid port in URL: {url!r}") from e
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    if port is not None and (parts.scheme, port) not in (("http", 80), ("https", 443)):
        netloc = f"{host}:{port}"
    else:
        netloc = host
    return urlunsplit((parts.scheme, netloc, _resolve_path(parts.path), parts.query, ""))


def document_id(canonical_url: str) -> str:
    parts = urlsplit(canonical_url)
    return f"{slugify(_slug_path(parts), _URL_SLUG_MAX)}--{_hash16(canonical_url)}"


def _slug_path(parts) -> str:
    """Hostname and path; credentials are never part of a document slug."""
    return (parts.hostname or "") + parts.path
