"""Crawl4AI fetch paths: local browser and Bright Data Scraping Browser."""

import asyncio
import base64
import os
import re
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from silvermine.session import utc_now_iso
from silvermine.util import extension_for
from silvermine.fetchers.base import FetcherConfigurationError, FetchResult, Fetcher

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

# In the browser context, refetch the final URL only when the browser is
# displaying a PDF, and turn that response into a download. Crawl4AI's
# `pdf=True` output is a browser printout, not the original response, so only
# `downloaded_files` is valid PDF ground truth. Ordinary HTML pages must not
# pay for a second network request just to learn that they are not PDFs.
_PDF_DOWNLOAD_JS = """
if (document.contentType !== "application/pdf" &&
    !document.querySelector('embed[type="application/pdf"], object[type="application/pdf"]')) {
  window.__silvermine_pdf_checked = true;
} else {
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
}
"""

# Definite challenge markup appears only on interstitial pages. Generic widget
# markup can protect an ordinary article's secondary form, so it counts only
# when the page has almost no visible content.
_CHALLENGE_ATTRS = (
    "cf-challenge",
    "challenge-platform",
    "px-captcha",
    "perimeterx",
    "datadome",
    "dd-captcha",
)
_WIDGET_ATTRS = ("cf-turnstile", "g-recaptcha", "h-captcha")
_CHALLENGE_SOURCES = (
    "challenges.cloudflare.com",
    "cdn-cgi/challenge-platform",
    "px-cdn.net",
    "captcha-delivery.com",
)
_WIDGET_SOURCES = ("google.com/recaptcha", "hcaptcha.com", "datadome.co")
_WIDGET_MAX_TEXT_CHARS = 500


class _ChallengeParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.definite = False
        self.widget = False
        self.visible_chars = 0
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._ignored_depth += 1
        self._inspect(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._inspect(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth:
            self.visible_chars += len(data.strip())

    def _inspect(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            marker = (value or "").lower()
            if name in ("id", "class"):
                if self._has_marker(marker, _CHALLENGE_ATTRS):
                    self.definite = True
                elif self._has_marker(marker, _WIDGET_ATTRS):
                    self.widget = True
            if tag in ("script", "iframe") and name in ("src", "data-src") and value:
                source = value.lower()
                if any(challenge in source for challenge in _CHALLENGE_SOURCES):
                    self.definite = True
                elif any(widget in source for widget in _WIDGET_SOURCES):
                    self.widget = True

    @staticmethod
    def _has_marker(value: str, markers: tuple[str, ...]) -> bool:
        # A marker may carry a provider suffix (`cf-challenge-running`) but
        # must be its own token, so article links and data attributes cannot
        # turn a mention into a challenge.
        return any(
            token == marker or token.startswith(f"{marker}-")
            for token in value.split()
            for marker in markers
        )


def is_challenge(html: str) -> bool:
    """Detect a blocking interstitial, never provider names in article text."""
    parser = _ChallengeParser()
    parser.feed(html)
    return parser.definite or (parser.widget and parser.visible_chars < _WIDGET_MAX_TEXT_CHARS)


class Crawl4AIFetcher(Fetcher):
    """One Crawl4AI browser path.

    With `cdp_url=None` this is the local fetch. With a CDP endpoint it is the
    Bright Data Scraping Browser fallback; `name` records which path succeeded.
    """

    def __init__(self, cdp_url: str | None = None, name: str = LOCAL_NAME) -> None:
        self.name = name
        self._cdp_url = cdp_url
        self._loop: asyncio.AbstractEventLoop | None = None
        self._crawler = None
        self._downloads: tempfile.TemporaryDirectory | None = None

    def fetch(self, url: str, body_path: Path) -> FetchResult:
        try:
            return self._run(self._fetch(url, body_path))
        except Exception as e:
            error = self._safe_error(e)
            if self._is_cdp_auth_failure(error):
                raise FetcherConfigurationError(
                    f"{self.name}: CDP authentication failed (407); verify the zone credentials "
                    f"and allow this machine's IP in Bright Data. {error}"
                ) from e
            return self._failure(url, error)

    def close(self) -> None:
        if self._loop is not None:
            self._loop.run_until_complete(self._stop_crawler())
            self._loop.close()
            self._loop = None
        if self._downloads is not None:
            self._downloads.cleanup()
            self._downloads = None

    def _run(self, coroutine):
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
        return self._loop.run_until_complete(coroutine)

    async def _stop_crawler(self) -> None:
        if self._crawler is not None:
            await self._crawler.close()
            self._crawler = None

    async def _fetch(self, url: str, body_path: Path) -> FetchResult:
        from crawl4ai import CrawlerRunConfig

        try:
            crawler = await self._start_crawler()
            run_config = CrawlerRunConfig(
                js_code_before_wait=_PDF_DOWNLOAD_JS,
                wait_for="js:() => window.__silvermine_pdf_checked === true",
                wait_for_timeout=5000,
                verbose=False,
            )
            result = await crawler.arun(url=url, config=run_config)
            return await self._result(url, result, body_path)
        finally:
            # Bright Data allows one domain per browser session, so the remote
            # session must not outlive the document that established it.
            if self._cdp_url:
                await self._stop_crawler()

    async def _start_crawler(self):
        from crawl4ai import AsyncWebCrawler, BrowserConfig

        if self._crawler is not None:
            return self._crawler
        os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")
        if self._downloads is None:
            self._downloads = tempfile.TemporaryDirectory(prefix="silvermine-download-")
        browser_config = BrowserConfig(
            browser_type="chromium",
            headless=True,
            accept_downloads=True,
            downloads_path=self._downloads.name,
            verbose=False,
            # Bright Data forbids UA overrides; an empty string skips
            # Crawl4AI's forced User-Agent and client-hint headers.
            **(
                {
                    "cdp_url": self._cdp_url,
                    "user_agent": "",
                    # Stop the local Playwright transport when the fetcher
                    # closes; the remote Scraping Browser is disconnected.
                    "cdp_cleanup_on_close": True,
                }
                if self._cdp_url
                else {}
            ),
        )
        crawler = AsyncWebCrawler(config=browser_config)
        await crawler.start()
        self._crawler = crawler
        return crawler

    async def _result(self, url: str, result, body_path: Path) -> FetchResult:
        status = self._status(result)
        if status is not None and status >= 400:
            return self._failure(url, f"HTTP {status}", result)

        download = self._downloaded_pdf(result)
        if download is not None:
            body, media = download
            final_url = str(getattr(result, "url", None) or url)
            return self._store_recovered(url, final_url, self._status(result), media, body, body_path)

        if getattr(result, "downloaded_files", None):
            return self._failure(url, "download did not produce a valid PDF", result)

        if self._is_direct_download(result):
            return await self._capture_download(url, body_path)

        if not result.success:
            error = getattr(result, "error_message", None) or "crawl4ai reported failure"
            return self._failure(url, self._concise_result_error(error), result)

        html = getattr(result, "html", "") or ""
        if not html.strip():
            return self._failure(url, "empty body", result)
        if is_challenge(html):
            return self._failure(url, "anti-bot challenge detected", result)

        content_type = self._header(result, "content-type") or "text/html"
        media = content_type.split(";", 1)[0].strip().lower()
        if media == "application/pdf":
            return self._failure(
                url, "PDF response was not downloaded; browser PDF-viewer HTML refused", result
            )
        return self._store(url, result, body_path, html.encode("utf-8"), content_type)

    @staticmethod
    def _concise_result_error(error: str) -> str:
        error = error.strip()
        prefix = "Blocked by anti-bot protection: Structural:"
        if error.startswith(prefix):
            return f"unusable rendered HTML:{error[len(prefix):]}"
        # Crawl4AI wraps navigation failures in a generic first line, then
        # appends the actionable protocol error, call log, and source context.
        # The last line before those diagnostics is the reason to preserve.
        diagnostics = "\nCall log:"
        main = error.split(diagnostics, 1)[0].split("\nCode context:", 1)[0]
        lines = [line.strip() for line in main.splitlines() if line.strip()]
        return lines[-1] if lines else error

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
        # Provider exceptions append long call logs; the first line carries the
        # actionable reason, and everything after it repeats connection state.
        text = str(error).strip()
        first_line = text.splitlines()[0] if text else type(error).__name__
        safe = f"{type(error).__name__}: {first_line}"
        if self._cdp_url:
            safe = safe.replace(self._cdp_url, "<cdp-endpoint>")
        return re.sub(r"\bwss?://\S+", "<cdp-endpoint>", safe)

    def _is_cdp_auth_failure(self, error: str) -> bool:
        return bool(self._cdp_url) and "connect_over_cdp" in error and "407 Auth Failed" in error

    def _failure(self, url: str, error: str, result=None) -> FetchResult:
        return FetchResult(
            requested_url=url,
            final_url=str(getattr(result, "url", None) or url),
            fetcher=self.name,
            fetched_at=utc_now_iso(),
            http_status=self._status(result) if result is not None else None,
            content_type=self._header(result, "content-type") if result is not None else None,
            body_path=None,
            error=error,
        )


class BrightDataScrapingBrowserFetcher(Crawl4AIFetcher):
    def __init__(self, cdp_url: str) -> None:
        super().__init__(cdp_url=cdp_url, name=SCRAPING_BROWSER_NAME)
        if not cdp_url:
            raise ValueError("BRIGHTDATA_CDP_URL must not be empty")
