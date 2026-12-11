"""Pipeline orchestration: run and resume."""

import os
from dataclasses import asdict
from pathlib import Path

from silvermine import store
from silvermine.config import RunSpec, load_run
from silvermine.discovery import Discovery
from silvermine.documents import ManifestEntry, process_document
from silvermine.fetchers import BrightDataScrapingBrowserFetcher, Crawl4AIFetcher
from silvermine.serp import SerpClient
from silvermine.session import Session, Source


def run(run_path: Path, output_root: Path) -> Session:
    """Create a session, run discovery, then process documents in order."""
    return _execute(Session.create(Path(output_root), load_run(Path(run_path))))


def resume(session_dir: Path) -> Session:
    """Resume an existing session: finish discovery if incomplete,
    then continue document processing from checkpoints."""
    return _execute(Session.resume(Path(session_dir)))


def _execute(session: Session) -> Session:
    cdp_url = os.environ.get("BRIGHTDATA_CDP_URL")
    if not cdp_url:
        raise RuntimeError("BRIGHTDATA_CDP_URL is not set")
    if not session.sources_jsonl.exists():
        api_key = os.environ.get("BRIGHTDATA_API_KEY")
        if not api_key:
            raise RuntimeError("BRIGHTDATA_API_KEY is not set")
        client = _serp(api_key, session.run)
        try:
            Discovery(session, client).run()
        finally:
            client.close()
    _process_sources(session, _fetchers(cdp_url))
    return session


def _process_sources(session: Session, fetchers: list) -> None:
    """Process each queued source once, in order, skipping documents that
    already have a manifest entry."""
    done = {entry["document_id"] for entry in session.read_manifest()}
    for source in session.read_sources():
        if source.document_id in done:
            continue
        entry = process_document(source, session, fetchers)
        store.append_jsonl(session.manifest_jsonl, asdict(entry))


def _serp(api_key: str, run: RunSpec) -> SerpClient:
    return SerpClient(
        api_key,
        run.search.engine,
        run.search.locale,
        zone=os.environ.get("BRIGHTDATA_SERP_ZONE", "serp"),
    )


def _fetchers(cdp_url: str) -> list:
    return [
        Crawl4AIFetcher(),
        BrightDataScrapingBrowserFetcher(cdp_url),
    ]
