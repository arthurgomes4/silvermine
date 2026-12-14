"""Per-document processing: fetch, fallback, extract, write silver bundle."""

import json
import shutil
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from silvermine import store
from silvermine.blocks import Block, blocks_to_markdown, to_record
from silvermine.console import log
from silvermine.extraction import ExtractionError, extract
from silvermine.fetchers import FetchResult, Fetcher
from silvermine.session import Session, Source, utc_now_iso


@dataclass
class ManifestEntry:
    document_id: str
    canonical_url: str
    keyword_ids: list[str]
    fetch_status: str
    extraction_status: str
    fetcher: str | None
    silver_path: str | None
    error: str | None


def process_document(source: Source, session: Session, fetchers: list[Fetcher]) -> ManifestEntry:
    """Process one document to a terminal state and return its manifest entry.

    Fetch with each fetcher once, in order, until one succeeds; store the raw
    page, extract by format, write the silver bundle, then append the manifest
    entry. Expected fetch/extraction failures are recorded, not raised.
    """
    doc_dir = session.silver_path(source.document_id)
    existing = _load_document_json(doc_dir / "document.json")
    created_at = existing.get("created_at") if existing else None

    fetch = _reusable_fetch(existing, session)
    if fetch is None:
        _reject_orphan_raw_page(session, source.document_id)
        fetch = _fetch(source, session, fetchers)
    else:
        log(f"Reusing stored fetch for {source.canonical_url}")

    if fetch.error is not None:
        extraction = {"status": "skipped", "parser": None, "error": None}
    else:
        _checkpoint_document(session, source, fetch, _PENDING, created_at)
        extraction = _extract(session, source, fetch, doc_dir)
    record = _checkpoint_document(session, source, fetch, extraction, created_at)
    if extraction["status"] != "ok":
        # SPEC 9.1: blocks.jsonl, content.md, and assets/ exist only when
        # extraction succeeds; clear any stale artifacts from an earlier run.
        _remove_silver_artifacts(doc_dir)
    return ManifestEntry(
        document_id=source.document_id,
        canonical_url=source.canonical_url,
        keyword_ids=source.keyword_ids,
        fetch_status="failed" if fetch.error is not None else "ok",
        extraction_status=extraction["status"],
        fetcher=fetch.fetcher,
        silver_path=f"silver/{source.document_id}",
        error=fetch.error or extraction["error"],
    )


_PENDING = {"status": "pending", "parser": None, "error": None}


def _reusable_fetch(existing: dict | None, session: Session) -> FetchResult | None:
    if not existing:
        return None
    fetch = existing.get("fetch") or {}
    if fetch.get("error") is not None or not fetch.get("body_path"):
        return None
    if not (session.root / fetch["body_path"]).is_file():
        return None
    return FetchResult(**fetch)


def _reject_orphan_raw_page(session: Session, document_id: str) -> None:
    if any(path.is_file() for path in session.pages_dir.glob(f"{document_id}.*")):
        raise RuntimeError(f"raw page for {document_id} exists without a successful fetch record")


def _fetch(source: Source, session: Session, fetchers: list[Fetcher]) -> FetchResult:
    stem = session.pages_dir / source.document_id
    result: FetchResult | None = None
    errors: list[str] = []
    for index, fetcher in enumerate(fetchers):
        log(f"Fetching with {fetcher.name}")
        started = time.monotonic()
        result = fetcher.fetch(source.canonical_url, stem)
        elapsed = time.monotonic() - started
        if result.error is None:
            log(f"{fetcher.name} succeeded in {elapsed:.2f}s")
            break
        errors.append(f"{fetcher.name}: {result.error}")
        if index + 1 < len(fetchers):
            log(
                f"{fetcher.name} failed after {elapsed:.2f}s: {result.error}; "
                f"trying {fetchers[index + 1].name}"
            )
    if result is None:
        raise RuntimeError("no fetchers configured")
    if result.error is not None:
        result.error = " | ".join(errors)
    if result.body_path is not None:
        result.body_path = str(Path(result.body_path).relative_to(session.root))
    return result


def _extract(session: Session, source: Source, fetch: FetchResult, doc_dir: Path) -> dict:
    media = (fetch.content_type or "").split(";", 1)[0].strip().lower() or "unknown"
    log(f"Extracting {media}")
    try:
        blocks, parser = extract(
            fetch.content_type or "",
            session.root / fetch.body_path,
            doc_dir,
            fetch.body_path,
            fetch.final_url,
        )
    except ExtractionError as e:
        return {"status": "failed", "parser": None, "error": str(e)}
    _write_silver_bundle(doc_dir, blocks)
    return {"status": "ok", "parser": parser, "error": None}


def _load_document_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _checkpoint_document(
    session: Session, source: Source, fetch: FetchResult, extraction: dict, created_at: str | None
) -> dict:
    record = {
        "document_id": source.document_id,
        "canonical_url": source.canonical_url,
        "discoveries": source.discoveries,
        "ground_truth": {"page": fetch.body_path},
        "fetch": asdict(fetch),
        "extraction": extraction,
        "created_at": created_at or utc_now_iso(),
    }
    store.write_json(session.silver_path(source.document_id) / "document.json", record)
    return record


def _write_silver_bundle(doc_dir: Path, blocks: list[Block]) -> None:
    doc_dir.mkdir(parents=True, exist_ok=True)
    store.write_jsonl(doc_dir / "blocks.jsonl", [to_record(block) for block in blocks])
    (doc_dir / "content.md").write_text(blocks_to_markdown(blocks), encoding="utf-8")


def _remove_silver_artifacts(doc_dir: Path) -> None:
    for name in ("blocks.jsonl", "content.md"):
        (doc_dir / name).unlink(missing_ok=True)
    if (doc_dir / "assets").is_dir():
        shutil.rmtree(doc_dir / "assets")
