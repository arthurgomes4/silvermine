"""Small shared helpers."""

import hashlib
from pathlib import Path
from urllib.parse import urlsplit

_EXTENSIONS = {
    "text/html": "html",
    "application/xhtml+xml": "html",
    "application/pdf": "pdf",
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/svg+xml": "svg",
}


def extension_for(content_type: str | None, url: str) -> str:
    """File extension for a fetched body: content type first, then URL suffix."""
    media = (content_type or "").split(";", 1)[0].strip().lower()
    if media in _EXTENSIONS:
        return _EXTENSIONS[media]
    subtype = media.rsplit("/", 1)[-1]
    if media and subtype.isalnum():
        return subtype
    suffix = Path(urlsplit(url).path).suffix.lstrip(".").lower()
    return suffix if suffix.isalnum() else "bin"


def content_hash(url: str, length: int = 8) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:length]
