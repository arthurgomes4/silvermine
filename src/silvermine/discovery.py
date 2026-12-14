"""Discovery phase: SERP fetching with checkpoints, URL selection, dedup."""

import json

from silvermine.config import Keyword
from silvermine.console import log
from silvermine.naming import canonicalize_url, document_id, keyword_id
from silvermine.serp import SerpClient
from silvermine.session import Session, utc_now_iso
from silvermine.store import write_json, write_jsonl


class Discovery:
    def __init__(self, session: Session, serp: SerpClient) -> None:
        self.session = session
        self.serp = serp

    def run(self) -> None:
        """Fetch SERP pages for every keyword, then write sources.jsonl.

        Skips keywords checkpointed as complete; a missing keyword file starts
        at page 1, an incomplete one continues at pages.length + 1.
        """
        if self.session.sources_jsonl.exists():
            return
        keywords = self.session.run.keywords
        for index, keyword in enumerate(keywords, start=1):
            log(f"Keyword {index}/{len(keywords)}: {keyword.phrase!r}")
            self._process_keyword(keyword, keyword_id(keyword.phrase))
        self._write_sources(self.session.run.keywords)

    def _process_keyword(self, keyword: Keyword, keyword_id_value: str) -> None:
        """Fetch pages until url_limit unique canonical URLs or exhaustion.

        Checkpoints the keyword file atomically after each successful page.
        Reaching max_pages while the provider still returns URLs is a hard failure.
        """
        data = self._load_keyword_file(keyword_id_value) or {
            "keyword_id": keyword_id_value,
            "phrase": keyword.phrase,
            "url_limit": keyword.url_limit,
            "status": "in_progress",
            "pages": [],
        }
        if data["status"] == "complete":
            log(f"Keyword {keyword.phrase!r} already complete; skipping")
            return
        if data["pages"] and not data["pages"][-1]["response"].get("organic"):
            # The provider was already exhausted; the complete marker was lost
            # to an interrupted run. Never fetch past an empty page.
            log(f"Keyword {keyword.phrase!r} already exhausted; marking complete")
            data["status"] = "complete"
            self._checkpoint_keyword(keyword_id_value, data)
            return
        while len(self._unique_urls(data["pages"])) < keyword.url_limit:
            page = len(data["pages"]) + 1
            if page > self.session.run.search.max_pages:
                raise RuntimeError(
                    f"max_pages={self.session.run.search.max_pages} reached for "
                    f"{keyword.phrase!r} with {len(self._unique_urls(data['pages']))} of "
                    f"{keyword.url_limit} unique URLs; discovery did not terminate normally"
                )
            log(f"Fetching SERP page {page} for {keyword.phrase!r}")
            response = self.serp.fetch_page(keyword.phrase, page)
            data["pages"].append(
                {
                    "page": page,
                    "fetched_at": utc_now_iso(),
                    "request": {"query": keyword.phrase, "page": page},
                    "response": response,
                }
            )
            self._checkpoint_keyword(keyword_id_value, data)
            if not response.get("organic"):
                log(f"SERP results exhausted for {keyword.phrase!r} on page {page}")
                break
            unique = len(self._unique_urls(data["pages"]))
            log(f"SERP page {page}: unique URLs={unique}, limit={keyword.url_limit}")
        data["status"] = "complete"
        self._checkpoint_keyword(keyword_id_value, data)

    def _load_keyword_file(self, keyword_id_value: str) -> dict | None:
        path = self.session.keyword_path(keyword_id_value)
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _checkpoint_keyword(self, keyword_id_value: str, data: dict) -> None:
        write_json(self.session.keyword_path(keyword_id_value), data)

    def _unique_urls(self, pages: list[dict]) -> set[str]:
        return {canonical for canonical, _page, _position in _iter_results(pages)}

    def _write_sources(self, keywords: list[Keyword]) -> None:
        """Select top N unique canonical URLs per keyword, dedup globally,
        write sources.jsonl in discovery order."""
        sources: dict[str, dict] = {}
        for keyword in keywords:
            keyword_id_value = keyword_id(keyword.phrase)
            data = self._load_keyword_file(keyword_id_value)
            if data is None or data["status"] != "complete":
                raise RuntimeError(f"keyword {keyword.phrase!r} has no complete checkpoint")
            seen: set[str] = set()
            for canonical, page, position in _iter_results(data["pages"]):
                if len(seen) >= keyword.url_limit:
                    break
                if canonical in seen:
                    continue
                seen.add(canonical)
                record = sources.setdefault(
                    canonical,
                    {
                        "document_id": document_id(canonical),
                        "canonical_url": canonical,
                        "keyword_ids": [],
                        "discoveries": [],
                    },
                )
                record["keyword_ids"].append(keyword_id_value)
                record["discoveries"].append(
                    {"keyword_id": keyword_id_value, "serp_page": page, "position": position}
                )
        write_jsonl(self.session.sources_jsonl, list(sources.values()))
        log(f"URL selection complete: {len(sources)} unique documents")


def _iter_results(pages: list[dict]):
    """Yield (canonical_url, serp_page, position) in provider result order,
    skipping results without a usable http(s) URL. They stay in ground truth."""
    for entry in pages:
        for index, result in enumerate(entry["response"].get("organic", [])):
            link = result.get("link") or result.get("url")
            if not isinstance(link, str):
                continue
            try:
                canonical = canonicalize_url(link)
            except ValueError:
                continue
            yield canonical, entry["page"], result.get("position", index + 1)
