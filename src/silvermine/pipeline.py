"""Pipeline orchestration: run and resume."""

import os
from dataclasses import asdict
from pathlib import Path

from silvermine import store
from silvermine.config import load_run
from silvermine.discovery import Discovery
from silvermine.documents import process_document
from silvermine.fetchers import BrightDataScrapingBrowserFetcher, Crawl4AIFetcher
from silvermine.serp import SerpClient
from silvermine.session import Session


def run(run_path: Path, output_root: Path) -> Session:
    """Create a session, run discovery, then process documents in order."""
    return _execute(Session.create(Path(output_root), load_run(Path(run_path))))


def resume(session_dir: Path) -> Session:
    """Resume an existing session: finish discovery if incomplete,
    then continue document processing from checkpoints."""
    return _execute(Session.resume(Path(session_dir)))


def _execute(session: Session) -> Session:
    # -- URL Discovery stage --
    # sources.jsonl is the "URL discovery completed" checkpoint: if found when resuming, discovery already
    # ran, so SERP — and its API key requirement — is skipped entirely.
    if not session.sources_jsonl.exists():
        api_key = os.environ.get("BRIGHTDATA_API_KEY")
        if not api_key:
            raise RuntimeError("BRIGHTDATA_API_KEY is not set")
        client = SerpClient(
            api_key,
            session.run.search.engine,
            session.run.search.locale,
            zone=os.environ.get("BRIGHTDATA_SERP_ZONE", "serp"),
        )
        try:
            Discovery(session, client).run()
        finally:
            client.close()
    
    # -- Fetch And Process Stage --
    cdp_url = os.environ.get("BRIGHTDATA_CDP_URL")
    if not cdp_url:
        raise RuntimeError("BRIGHTDATA_CDP_URL is not set")
    fetchers = [Crawl4AIFetcher(), BrightDataScrapingBrowserFetcher(cdp_url)]

    # manifest entries mark completed documents; resume skips them and continues from checkpoints
    done = {entry["document_id"] for entry in session.read_manifest()}

    for source in session.read_sources():
        if source.document_id in done:
            continue
        entry = process_document(source, session, fetchers) # process the document and return the updated line to be added to the manifest
        store.append_jsonl(session.manifest_jsonl, asdict(entry)) # update the manifest
    return session
