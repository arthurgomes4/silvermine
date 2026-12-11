"""Crawl4AI fetch paths: local browser and Bright Data Scraping Browser."""

import asyncio
import base64
import re
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from silvermine.session import utc_now_iso
from silvermine.util import extension_for
from silvermine.fetchers.base import FetchResult, Fetcher

LOCAL_NAME = "crawl4ai"
SCRAPING_BROWSER_NAME = "brightdata_scraping_browser"

# Playwright 1.65 raises this on navigation to a direct download; Crawl4AI
# 0.9.6 tears the page down before its download handler can save the file.
_DOWNLOAD_STARTING = "Download is starting"
# Servers commonly label direct-download PDFs as generic binary types.
_RECOVERABLE_DOWNLOAD_TYPES = {"application/pdf", "binary/octet-stream", "application/octet-stream"}
_DOWNLOAD_WAIT_SECONDS = 60.0
_DOWNLOAD_POLL_SECONDS = 1.0
_DOWNLOAD_CHUNK_BYTES = 1024 * 1024

# The Scraping Browser download capture only intercepts requests made from a
# proxied page; a plain goto raises and Playwright download events never fire
# over CDP, so the URL is requested via an injected same-host anchor click.
_ANCHOR_CLICK_JS = """(url) => {
    const link = document.createElement("a");
    link.href = url;
    document.body.appendChild(link);
    link.click();
}"""

# In the browser context, refetch the final URL and turn a PDF response into a
# download. Crawl4AI's `pdf=True` output is a browser printout, not the original
# response, so only `downloaded_files` is valid PDF ground truth.
_PDF_DOWNLOAD_JS = """
try {
  const response = await fetch(window.location.href, {credentials: "include"});
  const contentType = (response.headers.get("content-type") || "").toLowerCase();
  if (contentType.includes("application/pdf")) {
    const blob = await response.blob();
    const href = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = href;
    link.download = "document.pdf";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(href);
  }
} finally {
  window.__silvermine_pdf_checked = true;
}
"""

_CHALLENGE_ATTRS = (
    "cf-challenge",
    "cf-turnstile",
    "challenge-platform",
    "px-captcha",
    "perimeterx",
    "datadome",
    "dd-captcha",
    "g-recaptcha",
    "h-captcha",
)
_CHALLENGE_SOURCES = (
    "challenges.cloudflare.com",
    "cdn-cgi/challenge-platform",
    "px-cdn.net",
    "datadome.co",
    "google.com/recaptcha",
    "hcaptcha.com",
)


class _ChallengeParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.detected = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._inspect(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._inspect(tag, attrs)

    def _inspect(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            marker = f"{name}={value or ''}".lower()
            if any(challenge in marker for challenge in _CHALLENGE_ATTRS):
                self.detected = True
                return
            if name in ("src", "data-src") and value:
                source = value.lower()
                if any(challenge in source for challenge in _CHALLENGE_SOURCES):
                    self.detected = True
                    return


def is_challenge(html: str) -> bool:
    """Detect live challenge markup, never textual mentions of providers."""
    parser = _ChallengeParser()
    parser.feed(html)
    return parser.detected


class Crawl4AIFetcher(Fetcher):
    """One Crawl4AI browser path.

    With `cdp_url=None` this is the local fetch. With a CDP endpoint it is the
    Bright Data Scraping Browser fallback; `name` records which path succeeded.
    """

    def __init__(self, cdp_url: str | None = None, name: str = LOCAL_NAME) -> None:
        self.name = name
        self._cdp_url = cdp_url

    def fetch(self, url: str, body_path: Path) -> FetchResult:
        try:
            return self._fetch(url, body_path)
        except Exception as e:
            return self._failure(url, self._safe_error(e))

    def _fetch(self, url: str, body_path: Path) -> FetchResult:
        from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig

        with tempfile.TemporaryDirectory(prefix="silvermine-download-") as downloads:
            browser_config = BrowserConfig(
                browser_type="chromium",
                headless=True,
                accept_downloads=True,
                downloads_path=downloads,
                # Bright Data forbids UA overrides; an empty string skips
                # Crawl4AI's forced User-Agent and client-hint headers.
                **(
                    {"cdp_url": self._cdp_url, "user_agent": ""}
                    if self._cdp_url
                    else {}
                ),
            )
            run_config = CrawlerRunConfig(
                js_code_before_wait=_PDF_DOWNLOAD_JS,
                wait_for="js:() => window.__silvermine_pdf_checked === true",
                wait_for_timeout=5000,
            )

            async def crawl():
                async with AsyncWebCrawler(config=browser_config) as crawler:
                    return await crawler.arun(url=url, config=run_config)

            result = asyncio.run(crawl())
            return self._result(url, result, body_path)

    def _result(self, url: str, result, body_path: Path) -> FetchResult:
        status = self._status(result)
        if status is not None and status >= 400:
            return self._failure(url, f"HTTP {status}")

        download = self._downloaded_pdf(result)
        if download is not None:
            body, media = download
            final_url = str(getattr(result, "url", None) or url)
            return self._store_recovered(url, final_url, self._status(result), media, body, body_path)

        if getattr(result, "downloaded_files", None):
            return self._failure(url, "download did not produce a valid PDF")

        if self._is_direct_download(result):
            return asyncio.run(self._capture_download(url, body_path))

        if not result.success:
            error = getattr(result, "error_message", None) or "crawl4ai reported failure"
            return self._failure(url, self._safe_error(RuntimeError(error)))

        html = getattr(result, "html", "") or ""
        if not html.strip():
            return self._failure(url, "empty body")
        if is_challenge(html):
            return self._failure(url, "anti-bot challenge detected")

        content_type = self._header(result, "content-type") or "text/html"
        media = content_type.split(";", 1)[0].strip().lower()
        if media == "application/pdf":
            return self._failure(url, "PDF response was not downloaded; browser PDF-viewer HTML refused")
        return self._store(url, result, body_path, html.encode("utf-8"), content_type)

    def _store(self, url: str, result, body_path: Path, body: bytes, content_type: str) -> FetchResult:
        path = body_path.with_suffix(f".{extension_for(content_type, url)}")
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(body)
        tmp.replace(path)
        return FetchResult(
            requested_url=url,
            final_url=str(getattr(result, "url", None) or url),
            fetcher=self.name,
            fetched_at=utc_now_iso(),
            http_status=self._status(result),
            content_type=content_type,
            body_path=str(path),
            error=None,
        )

    def _downloaded_pdf(self, result) -> tuple[bytes, str] | None:
        content_type = self._header(result, "content-type") or ""
        media = content_type.split(";", 1)[0].strip().lower()
        for downloaded in getattr(result, "downloaded_files", None) or []:
            body = Path(downloaded).read_bytes()
            if body.startswith(b"%PDF-") and media in _RECOVERABLE_DOWNLOAD_TYPES:
                return body, media
        return None

    @staticmethod
    def _is_direct_download(result) -> bool:
        message = getattr(result, "error_message", None) or ""
        return not result.success and _DOWNLOAD_STARTING in message

    async def _capture_download(self, url: str, body_path: Path) -> FetchResult:
        """Re-request a direct-download URL and capture the download in the
        same fetch path: locally launched, or over the CDP endpoint for the
        Scraping Browser fallback. Raises on any validation failure so
        `fetch` records it as this path's fetch failure.
        """
        if self._cdp_url:
            return await self._capture_scraping_browser_download(url, body_path)
        return await self._capture_local_download(url, body_path)

    async def _capture_local_download(self, url: str, body_path: Path) -> FetchResult:
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(accept_downloads=True)
            try:
                page = await context.new_page()
                responses = []
                # Playwright's handler wrapping needs a plain function; a
                # bound builtin like list.append cannot carry its wrapper attr.
                page.on("response", lambda response: responses.append(response))
                async with page.expect_download() as pending:
                    try:
                        await page.goto(url, wait_until="commit")
                    except Exception as e:
                        if _DOWNLOAD_STARTING not in str(e):
                            raise
                download = await pending.value
                failure = await download.failure()
                if failure:
                    raise RuntimeError(f"browser download failed: {failure}")
                with tempfile.TemporaryDirectory(prefix="silvermine-download-") as tmp:
                    downloaded = Path(tmp) / "download"
                    await download.save_as(downloaded)
                    body = downloaded.read_bytes()
                response = self._navigation_response(responses, str(download.url))
                status = response.status
                if status is None or status >= 400:
                    raise RuntimeError(f"HTTP {status}")
                media = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                return self._store_recovered(url, str(download.url), status, media, body, body_path)
            finally:
                await browser.close()

    async def _capture_scraping_browser_download(self, url: str, body_path: Path) -> FetchResult:
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(self._cdp_url)
            try:
                context = browser.contexts[0]
                page = await context.new_page()
                session = await context.new_cdp_session(page)
                await session.send(
                    "Download.enable",
                    {"allowedContentTypes": sorted(_RECOVERABLE_DOWNLOAD_TYPES)},
                )
                origin = urlsplit(url)
                download_started = asyncio.Event()
                session.on("Download.downloadRequest", lambda _event: download_started.set())
                await page.goto(f"{origin.scheme}://{origin.netloc}/", wait_until="commit")
                await page.evaluate(_ANCHOR_CLICK_JS, url)
                await self._wait_for_download_start(download_started)
                completed = await self._completed_download(session)
                body = await self._downloaded_body(session, completed["id"])
                media = (completed.get("contentType") or "").split(";", 1)[0].strip().lower()
                # The Scraping Browser download capture exposes no HTTP status.
                return self._store_recovered(url, completed["url"], None, media, body, body_path)
            finally:
                await browser.close()

    @staticmethod
    async def _wait_for_download_start(download_started: asyncio.Event) -> None:
        try:
            await asyncio.wait_for(download_started.wait(), _DOWNLOAD_WAIT_SECONDS)
        except asyncio.TimeoutError as e:
            raise RuntimeError(f"browser download did not start within {_DOWNLOAD_WAIT_SECONDS:.0f}s") from e

    async def _completed_download(self, session) -> dict:
        deadline = time.monotonic() + _DOWNLOAD_WAIT_SECONDS
        while time.monotonic() < deadline:
            completed = await session.send("Download.getLastCompleted")
            if completed.get("id"):
                return completed
            await asyncio.sleep(_DOWNLOAD_POLL_SECONDS)
        raise RuntimeError(f"browser download did not complete within {_DOWNLOAD_WAIT_SECONDS:.0f}s")

    @staticmethod
    async def _downloaded_body(session, download_id: str) -> bytes:
        chunks = []
        offset = 0
        while True:
            info = await session.send(
                "Download.getDownloadedBody",
                {"id": download_id, "offset": offset, "size": _DOWNLOAD_CHUNK_BYTES},
            )
            chunk = base64.b64decode(info["body"]) if info.get("base64Encoded") else info["body"].encode("utf-8")
            chunks.append(chunk)
            offset += len(chunk)
            if info.get("eof") or not chunk:
                return b"".join(chunks)

    def _store_recovered(
        self, url: str, final_url: str, status: int | None, media: str, body: bytes, body_path: Path
    ) -> FetchResult:
        if not body.startswith(b"%PDF-"):
            raise RuntimeError("recovered download is not a PDF")
        if media not in _RECOVERABLE_DOWNLOAD_TYPES:
            raise RuntimeError(f"unsupported download content type: {media}")
        # Generic binary PDF responses are normalized to application/pdf.
        return self._store(
            url,
            SimpleNamespace(url=final_url, status_code=status, redirected_status_code=None),
            body_path,
            body,
            "application/pdf",
        )

    @staticmethod
    def _navigation_response(responses: list, final_url: str):
        matching = [
            r for r in responses if r.request.is_navigation_request() and r.url == final_url
        ]
        if not matching:
            raise RuntimeError(f"no navigation response captured for {final_url}")
        return matching[-1]

    @staticmethod
    def _status(result) -> int | None:
        redirected = getattr(result, "redirected_status_code", None)
        return redirected or getattr(result, "status_code", None)

    @staticmethod
    def _header(result, name: str) -> str | None:
        headers = getattr(result, "response_headers", None) or {}
        if isinstance(headers, dict):
            for key, value in headers.items():
                if str(key).lower() == name:
                    return str(value)
        return None

    def _safe_error(self, error: Exception) -> str:
        text = f"{type(error).__name__}: {error}"
        if self._cdp_url:
            text = text.replace(self._cdp_url, "<cdp-endpoint>")
        text = re.sub(r"\bwss?://\S+", "<cdp-endpoint>", text)
        return text

    def _failure(self, url: str, error: str) -> FetchResult:
        return FetchResult(
            requested_url=url,
            final_url=url,
            fetcher=self.name,
            fetched_at=utc_now_iso(),
            http_status=None,
            content_type=None,
            body_path=None,
            error=error,
        )


class BrightDataScrapingBrowserFetcher(Crawl4AIFetcher):
    def __init__(self, cdp_url: str) -> None:
        super().__init__(cdp_url=cdp_url, name=SCRAPING_BROWSER_NAME)
        if not cdp_url:
            raise ValueError("BRIGHTDATA_CDP_URL must not be empty")
