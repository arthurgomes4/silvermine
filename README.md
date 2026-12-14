# Silver Mine

Scours the web, pulls ground-truth sources, and produces per-session "silver" bundles of canonical, ordered content blocks for LLM extraction and embedding workflows.

## Install

```bash
uv sync
uv run python -m playwright install chromium
uv run docling-tools models download --output-dir .docling/models
```

Model weights live in `.docling/models` (gitignored). They must be downloaded before the first PDF conversion — Docling fails hard when the path is set but missing, and never falls back to a lazy download.

## Configure

Create a `.env` file or export these variables:

```bash
BRIGHTDATA_API_KEY=...
BRIGHTDATA_CDP_URL=wss://brd-customer-...-zone-...:...@brd.superproxy.io:9222
BRIGHTDATA_SERP_ZONE=serp_api1
DOCLING_ARTIFACTS_PATH=.docling/models
```

`BRIGHTDATA_API_KEY` is required for SERP discovery. `BRIGHTDATA_CDP_URL` is required for the Scraping Browser fallback. Neither value is written to session artifacts. The Scraping Browser zone must allow the machine's current public IP; a CDP `407 ip_forbidden` is treated as a fatal configuration error instead of being retried for every URL. Bright Data limits a browser session to one domain, so Silvermine opens a fresh Scraping Browser session for each fallback document. `DOCLING_ARTIFACTS_PATH` keeps Docling model weights inside the project instead of `~/.cache/docling`; it is resolved from the working directory, so use an absolute path if you run from elsewhere, and it must match the `--output-dir` from the install step.

## Run

Create a `run.jsonc` file:

```jsonc
{
  // Names the session and its output directory.
  "label": "European energy market",
  "keywords": [
    {
      "phrase": "European energy market 2026",
      // Maximum unique URLs selected for this phrase.
      "url_limit": 2
    }
  ],
  "search": {
    // Only "google" is currently supported.
    "engine": "google",
    // Language-region locale, e.g. "en-US", "en-GB", or "de-DE".
    "locale": "en-US",
    // Safety cap on search-result pages fetched per keyword.
    "max_pages": 10
  }
}
```

`label` and a non-empty `keywords` list are required. Each keyword needs a non-empty `phrase`, unique after trimming, and a positive integer `url_limit`. The optional `search` fields default to the values shown; JSONC comments and trailing commas are allowed.

```bash
uv run silvermine run path/to/run.jsonc --output-root sessions
uv run silvermine resume sessions/<session_id>
```

The complete `sessions/<session_id>/` directory is the output. `manifest.jsonl` marks completed documents; resume skips them and continues from checkpoints.

## Test

```bash
# Fast, deterministic unit suite
uv run --with pytest pytest

# Real local browser and Docling extraction
SILVERMINE_INTEGRATION=1 uv run --with pytest pytest -m integration

# Paid Bright Data SERP, Scraping Browser, and remote download tests
SILVERMINE_LIVE=1 uv run --with pytest pytest -m live
```

For the live direct-download test, also set `SILVERMINE_LIVE_PDF_URL` to a public URL that returns a PDF attachment.
