"""Bright Data SERP API client."""

import json
import time
from urllib.parse import quote_plus, urlsplit

import httpx

from silvermine.console import log

REQUEST_URL = "https://ub.api.brightdata.com/request"
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 15.0
REQUEST_INTERVAL_SECONDS = 4.0
TRANSIENT_STATUSES = frozenset({429, 502, 503, 504})


class SerpError(Exception):
    """Transport/provider failure after retries, or an empty/malformed payload."""


def _provider_failure(response: httpx.Response) -> tuple[bool, str] | None:
    """Classify a failed provider response as (transient, detail); None on success.

    The direct API reports target-level failures through x-brd-* headers with
    outer HTTP 200 and often an empty body. HTTP 429/502/503/504 are transient.
    """
    headers = response.headers
    code = headers.get("x-brd-error-code") or headers.get("x-brd-err-code")
    message = headers.get("x-brd-error") or headers.get("x-brd-err-msg")
    try:
        inner = int(headers["x-brd-status-code"])
    except (KeyError, ValueError):
        inner = None
    status = response.status_code if response.status_code >= 400 else inner
    if not code and (status is None or status < 400):
        return None
    detail = " ".join(
        part for part in (f"HTTP {status}" if status is not None else None, code, message) if part
    )
    return status in TRANSIENT_STATUSES, detail


class SerpClient:
    def __init__(self, api_key: str, engine: str, locale: str, zone: str = "serp") -> None:
        if engine != "google":
            raise ValueError(f"unsupported search engine: {engine!r}")
        self._zone = zone
        self._locale = locale
        self._paced = False
        self._client = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            timeout=httpx.Timeout(60.0),
        )

    def close(self) -> None:
        self._client.close()

    def fetch_page(self, phrase: str, page: int) -> dict:
        """Fetch one SERP page and return the provider response unchanged.

        Retries up to two times on transport errors and transient provider
        failures, backing off before the latter (three attempts total).
        Raises SerpError on exhaustion or on a permanent provider failure
        or an empty/malformed payload.
        """
        if self._paced:
            time.sleep(REQUEST_INTERVAL_SECONDS)
        self._paced = True
        payload = {
            "zone": self._zone,
            "url": self._search_url(phrase, page),
            "format": "raw",
            "data_format": "parsed_light",
        }
        for attempt in range(MAX_ATTEMPTS):
            try:
                response = self._client.post(REQUEST_URL, json=payload)
            except httpx.TransportError as e:
                if attempt == MAX_ATTEMPTS - 1:
                    raise SerpError(f"SERP request failed after {MAX_ATTEMPTS} attempts: {phrase!r} page {page}")
                log(
                    f"SERP attempt {attempt + 1}/{MAX_ATTEMPTS} failed for {phrase!r}, "
                    f"page {page}; retrying: {type(e).__name__}: {e}"
                )
                continue
            failure = _provider_failure(response)
            if failure is not None:
                transient, detail = failure
                if transient and attempt < MAX_ATTEMPTS - 1:
                    log(
                        f"SERP attempt {attempt + 1}/{MAX_ATTEMPTS} failed for {phrase!r}, "
                        f"page {page}; retrying in {BACKOFF_SECONDS:.0f}s: {detail}"
                    )
                    time.sleep(BACKOFF_SECONDS)
                    continue
                raise SerpError(f"SERP provider failure: {detail}: {phrase!r} page {page}")
            return self._parse(response, phrase, page)
        raise AssertionError("unreachable")

    def _parse(self, response: httpx.Response, phrase: str, page: int) -> dict:
        if not response.content:
            raise SerpError(f"empty SERP response body: {phrase!r} page {page}")
        try:
            data = json.loads(response.content)
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise SerpError(f"malformed SERP response payload: {phrase!r} page {page}") from e
        if not isinstance(data, dict) or not isinstance(data.get("organic"), list):
            raise SerpError(f"malformed SERP response payload: {phrase!r} page {page}")
        for index, entry in enumerate(data["organic"]):
            link = None
            if isinstance(entry, dict):
                link = entry.get("link") or entry.get("url")
            if not isinstance(link, str) or not link.strip():
                raise SerpError(f"malformed SERP organic entry {index}: {phrase!r} page {page}")
            try:
                parsed_link = urlsplit(link)
            except ValueError as e:
                raise SerpError(f"malformed SERP organic entry {index}: {phrase!r} page {page}") from e
            if parsed_link.username is not None or parsed_link.password is not None:
                raise SerpError(f"SERP organic entry contains URL credentials: {phrase!r} page {page}")
            position = entry.get("position")
            if position is not None and (not isinstance(position, int) or isinstance(position, bool) or position < 1):
                raise SerpError(f"malformed SERP result position at entry {index}: {phrase!r} page {page}")
        return data

    def _search_url(self, phrase: str, page: int) -> str:
        locale = self._locale.split("-", 1)
        hl = locale[0].lower()
        gl = locale[1].lower() if len(locale) > 1 else ""
        return (
            f"https://www.google.com/search?q={quote_plus(phrase)}"
            f"&hl={quote_plus(hl)}&gl={quote_plus(gl)}&num=10&start={10 * (page - 1)}"
        )
