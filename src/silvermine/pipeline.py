"""Pipeline orchestration: run and resume."""

import os
from dataclasses import asdict
from pathlib import Path

from silvermine import store
from silvermine.config import load_run
from silvermine.console import log
from silvermine.discovery import Discovery
from silvermine.documents import process_document
from silvermine.fetchers import BrightDataScrapingBrowserFetcher, Crawl4AIFetcher
from silvermine.serp import SerpClient
from silvermine.session import Session


def run(run_path: Path, output_root: Path) -> Session:
    """Create a session, run discovery, then process documents in order."""
    session = Session.create(Path(output_root), load_run(Path(run_path)))
    log(f"Starting session: {session.root}")
    return _execute(session)


def resume(session_dir: Path) -> Session:
    """Resume an existing session: finish discovery if incomplete,
    then continue document processing from checkpoints."""
    session = Session.resume(Path(session_dir))
    log(f"Resuming session: {session.root}")
    return _execute(session)


def _execute(session: Session) -> Session:
    # -- URL Discovery stage --
    # sources.jsonl is the "URL discovery completed" checkpoint: if found when resuming, discovery already
    # ran, so SERP — and its API key requirement — is skipped entirely.
    if not session.sources_jsonl.exists():
        log("Starting URL discovery")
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
    else:
        log("URL discovery already complete; using sources.jsonl")

    # -- Fetch And Process Stage --
    cdp_url = os.environ.get("BRIGHTDATA_CDP_URL")
    if not cdp_url:
        raise RuntimeError("BRIGHTDATA_CDP_URL is not set")
    fetchers = [Crawl4AIFetcher(), BrightDataScrapingBrowserFetcher(cdp_url)]

    # manifest entries mark completed documents; resume skips them and continues from checkpoints
    sources = session.read_sources()
    done = {entry["document_id"] for entry in session.read_manifest()}
    total = len(sources)
    log(f"Processing documents: {total} queued, {len(done)} already complete")

    try:
        for index, source in enumerate(sources, start=1):
            if source.document_id in done:
                log(f"[{index}/{total}] Skipping completed {source.canonical_url}")
                continue
            log(f"[{index}/{total}] Processing {source.canonical_url}")
            entry = process_document(source, session, fetchers) # process the document and return the updated line to be added to the manifest
            store.append_jsonl(session.manifest_jsonl, asdict(entry)) # update the manifest
            error = f"; error={entry.error}" if entry.error is not None else ""
            log(f"[{index}/{total}] Completed: fetch={entry.fetch_status}, extraction={entry.extraction_status}{error}")

        manifest = session.read_manifest()
        extracted = sum(entry["extraction_status"] == "ok" for entry in manifest)
        fetch_failures = sum(entry["fetch_status"] == "failed" for entry in manifest)
        extraction_failures = sum(entry["extraction_status"] == "failed" for entry in manifest)
        log(
            f"Session complete: {extracted} extracted, "
            f"{fetch_failures} fetch failures, {extraction_failures} extraction failures"
        )
    finally:
        for fetcher in fetchers:
            fetcher.close()
    log(f"Output: {session.root}")
    return session
