# Silver Mine

Scours the web, pulls ground-truth sources, and produces per-session "silver" bundles of canonical, ordered content blocks for LLM extraction and embedding workflows.

## Install

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e .
python -m playwright install chromium
```

Docling downloads its models the first time a PDF is processed.

## Configure

Create a `.env` file or export these variables:

```text
BRIGHTDATA_API_KEY=...
BRIGHTDATA_CDP_URL=wss://brd-customer-...-zone-...:...@brd.superproxy.io:9222
# optional
BRIGHTDATA_SERP_ZONE=serp
```

`BRIGHTDATA_API_KEY` is required for SERP discovery. `BRIGHTDATA_CDP_URL` is required for the Scraping Browser fallback. Neither value is written to session artifacts.

## Run

```bash
silvermine run path/to/run.json --output-root sessions
silvermine resume sessions/<session_id>
```

The complete `sessions/<session_id>/` directory is the output. `manifest.jsonl` marks completed documents; resume skips them and continues from checkpoints.

## Test

```bash
# Fast, deterministic unit suite
pytest

# Real local browser and Docling extraction
SILVERMINE_INTEGRATION=1 pytest -m integration

# Paid Bright Data SERP, Scraping Browser, and remote download tests
SILVERMINE_LIVE=1 pytest -m live
```

For the live direct-download test, also set `SILVERMINE_LIVE_PDF_URL` to a public URL that returns a PDF attachment.
