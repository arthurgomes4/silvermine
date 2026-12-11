"""Fetch contract shared by all fetchers."""

from dataclasses import dataclass
from pathlib import Path


@dataclass
class FetchResult:
    requested_url: str
    final_url: str
    fetcher: str
    fetched_at: str
    http_status: int | None
    content_type: str | None
    body_path: str | None
    error: str | None


class Fetcher:
    """A fetch path is attempted once per document.

    `body_path` is the target path *stem* under ground_truth/pages; the
    fetcher appends the extension derived from the response content type and
    stores format-specific ground truth at that final path, which it reports
    back in FetchResult.body_path.
    """

    name: str

    def fetch(self, url: str, body_path: Path) -> FetchResult:
        """Fetch `url` and store its ground truth at `body_path`.

        A fetch fails on raised errors, timeouts, HTTP >= 400, empty bodies,
        or detected anti-bot challenges. Failures are returned as FetchResult
        with `error` set, not raised.
        """
        raise NotImplementedError
