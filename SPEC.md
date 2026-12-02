## Goal

Web to Silver Data Processing

The pipeline turns keyword-driven web sources into per-session **silver bundles** of canonical, ordered content blocks. It preserves raw source evidence separately so every derived artifact can be traced back to the page and search result that produced it.

The core path is **dual-fetch → parse → ordered blocks → persist**. Version 1 supports HTML and PDF sources. Sheets, social posts, OCR, vision extraction, LangExtract annotations, and other enrichments are future extensions.

## Pipeline Working

```text
Search keywords + per-keyword URL limits
      │
      ▼
Bright Data SERP API
Fetch pages until each keyword has enough URLs
      │
      ▼
Store SERP ground truth
One <keyword_id>.json containing all fetched pages
      │
      ▼
Select the top N unique canonical URLs per keyword
Deduplicate selected URLs across keywords
Retain all discovery associations
      │
      ▼
Crawl4AI — primary fetch
      │
      ├── success ───────────────────────────────┐
      │                                          │
      └── failure                                │
             │                                   │
             ▼                                   │
      Bright Data — fallback fetch               │
             │                                   │
             ├── success ────────────────────────┤
             │                                   │
             └── failure ──► Record fetch failure│
                            in manifest          │
                                                 ▼
                                  Store raw page ground truth
                                                 │
                                                 ▼
                                  Parse / normalize by format
                                   HTML → Markdown
                                   PDF/layout → Docling
                                                 │
                                                 ▼
                                  Emit canonical ordered blocks
                                    text │ table │ image
                                                 │
                                                 ├── Persist assets in silver bundle
                                                 │
                                                 ├ - - ► [Future: OCR / vision]
                                                 ├ - - ► [Future: LangExtract]
                                                 └ - - ► [Future: validators / enrichers]
                                                 │
                                                 ▼
                                  Write silver bundle
                  document.json + blocks.jsonl + content.md + assets/
                                                 │
                                                 ▼
                                        Update manifest
```

Dashed branches are optional extensions.

Processing has two phases:

1. **Discovery:** fetch SERP pages until each keyword has its requested number of unique canonical URLs or no further results are available, store all fetched pages in one keyword file, then select each keyword's top N URLs and deduplicate the selected URLs across keywords while retaining every selected discovery association.
2. **Document processing:** process each unique URL sequentially in discovery order: fetch with Crawl4AI, fall back to Bright Data on fetch failure, store the raw page, parse it into ordered blocks, and write the silver bundle with its derived assets.

Both fetchers produce a common page representation so downstream processing is provider-independent. Expected fetch and extraction failures are recorded in `manifest.jsonl`; unexpected errors remain loud.

## Pipeline Output

```text
sessions/<session_id>/
├── session.json
├── sources.jsonl
├── manifest.jsonl
├── ground_truth/
│   ├── serp/
│   │   └── <keyword_id>.json
│   └── pages/
│       └── <document_id>.<html|pdf|...>
└── silver/
    └── <document_id>/
        ├── document.json
        ├── content.md
        ├── blocks.jsonl
        └── assets/
            └── <image_id>.<png|jpg|...>
```

`ground_truth/` contains source evidence. Raw pages and stored provider responses are immutable; SERP keyword files are checkpointed as discovery progresses. Each SERP keyword file groups its page responses, with every provider payload preserved exactly as fetched. Each silver document is a self-contained, source-scoped evidence bundle containing derived content and assets. `blocks.jsonl`, `content.md`, and `assets/` appear only when extraction succeeds; `document.json` appears for every selected document:

- `ground_truth/serp/<keyword_id>.json` contains the keyword phrase, URL limit, completion status, and all fetched page responses. It is checkpointed after each successful page.
- `sources.jsonl` is the immutable document-processing queue, written once after discovery completes. Its existence marks discovery as complete.
- `document.json` is written for every selected document, including documents whose fetch failed. It contains source metadata, ground-truth references, all keyword/page/position discovery associations, fetch metadata, and extraction status.
- `blocks.jsonl` is the canonical representation. It preserves reading order through text, table, and image blocks. It is written only when extraction succeeds.
- Table blocks preserve verbatim cells, optional parsed values, header paths, units, periods, footnotes, and source provenance.
- Image blocks reference bundle-relative paths under `assets/` and store captions, alt text, nearby text, and provenance back to the original ground-truth page.
- `assets/` contains images exported from PDFs or downloaded while processing HTML, without a second copy under `ground_truth/`.
- `content.md` is a readable view generated from the same blocks; it is not an independent source of content.
- `manifest.jsonl` is the session-level processing index, with one entry per unique document, its deduplicated `keyword_ids`, and fetch or extraction failures.

## Running a Session

A run is described by a small JSON file:

```json
{
  "label": "European energy market",
  "keywords": [
    {
      "phrase": "European energy market 2026",
      "url_limit": 2
    }
  ],
  "search": {
    "engine": "google",
    "locale": "en-US",
    "max_pages": 10
  }
}
```

- `label` is required and becomes the session slug.
- `keywords` is required and non-empty. Each phrase is required and each `url_limit` is a positive integer.
- `search` is optional. Defaults are `google`, `en-US`, and `max_pages: 10`.
- The output root defaults to `sessions/` and may be overridden.

The pipeline reads the run file and writes output under `sessions/<session_id>/`.

Provider credentials are read from the environment, not from the run file. Bright Data uses `BRIGHTDATA_API_KEY`. Crawl4AI runs locally and requires no key. Credentials are never written to `session.json` or any other artifact.

## Session Lifecycle

A session directory is created once per run:

- The session ID is generated at start and never changes.
- Starting a new run with an existing session directory is a hard failure. Resume must explicitly target that session.
- `session.json` is written before discovery begins.
- Discovery runs for all keywords first and is resumable at SERP page checkpoints. API requests retain bounded retries.
- Successful discovery ends by writing `sources.jsonl`. Document processing then runs sequentially in that file's order.
- Resume keeps the same session ID and reads the original inputs from `session.json`. It resumes incomplete discovery or continues from the document fetch and extraction checkpoints.
- Expected per-document fetch and extraction failures are recorded and do not stop the session. Unexpected errors abort the session, which may then be resumed.

## Discovery

### SERP URL Limits

Each keyword input contains a phrase and a positive limit for the number of top sources to select:

```json
{
  "phrase": "European energy market 2026",
  "url_limit": 2
}
```

The pipeline requests pages sequentially until it has encountered `url_limit` unique canonical URLs for the keyword or the provider returns no further results. URLs are considered in provider result order. The final page may contain more URLs than needed: its complete response is still stored, but results beyond the keyword's limit are not selected for document processing. All fetched pages are stored in one `ground_truth/serp/<keyword_id>.json` file:

```json
{
  "keyword_id": "european-energy-market-2026--c419b3c1449843a8",
  "phrase": "European energy market 2026",
  "url_limit": 2,
  "status": "complete",
  "pages": [
    {
      "page": 1,
      "fetched_at": "2026-12-01T14:30:52Z",
      "request": {
        "query": "European energy market 2026",
        "page": 1
      },
      "response": {
        "results": [
          {
            "position": 1,
            "url": "https://example.com/energy-report"
          }
        ]
      }
    },
    {
      "page": 2,
      "fetched_at": "2026-12-01T14:30:54Z",
      "request": {
        "query": "European energy market 2026",
        "page": 2
      },
      "response": {
        "results": [
          {
            "position": 1,
            "url": "https://example.org/power-outlook"
          }
        ]
      }
    }
  ]
}
```

Each `response` preserves the provider payload for that page unchanged; the examples show only the fields relevant to URL discovery. URLs remain in their page responses rather than being duplicated into a separate list.

### SERP Termination

A keyword is exhausted when the provider returns no results or signals that no further pages exist. If `url_limit` unique canonical URLs have not been found by then, the keyword is processed with the URLs that were found.

`max_pages` is a safety cap. Reaching it while the provider is still returning new URLs is a hard failure, because it means discovery did not terminate normally.

SERP requests are retried up to two times on transport errors, for three attempts total. A failed request after retries aborts the session; resume continues from the last successful page checkpoint. An empty response body or malformed provider payload is also a hard failure.

### SERP Checkpoints and Resume

Each keyword file has a `status` of `"in_progress"` or `"complete"`:

- Create or update the file atomically after every successful SERP page. Only successful responses are checkpointed.
- Mark the keyword `"complete"` when its URL limit is reached or results are exhausted.
- A response fetched but not checkpointed is requested again on resume.

On resume:

- If `sources.jsonl` exists, discovery is already complete.
- Otherwise, read keywords from `session.json` in input order and skip keywords marked `"complete"`.
- A missing keyword file starts at page 1. An incomplete keyword continues at `pages.length + 1` after recomputing its unique canonical URLs from the stored responses.
- Write `sources.jsonl` after all keywords are complete.

Pages fetched during different attempts retain their own `fetched_at` timestamps. Discovery does not attempt to provide an atomic snapshot of search results.

### Keyword IDs

```text
<phrase-slug>--<phrase-hash>
```

- `phrase-slug` is the slug of the exact phrase as provided, truncated to 48 characters.
- `phrase-hash` is the first 16 lowercase hexadecimal characters of the SHA-256 hash of the exact phrase as provided, after trimming surrounding whitespace.
- A run containing the same phrase more than once is a hard failure.

## URL Selection and Deduplication

After discovery, each keyword selects its top `url_limit` unique canonical URLs in provider result order: ascending SERP page, then ascending result position.

- The first occurrence of a canonical URL is the selected discovery for that keyword. Later occurrences of the same URL within the same keyword are ignored and do not count toward the limit.
- A selected canonical URL encountered by multiple keywords is fetched, parsed, and stored only once per session. Each keyword keeps its own discovery association.
- Global deduplication does not backfill a keyword. If another keyword already selected one of its URLs, the later keyword simply keeps fewer unique documents.
- Discovery order is deterministic: input keyword order, ascending SERP page, then result position.
- Results that do not use `http` or `https` are ignored and do not count toward the limit. They remain in the SERP ground truth.

Canonicalization is intentionally simple:

- Trim surrounding whitespace.
- Lowercase the scheme and host.
- Remove the fragment.
- Remove default ports.
- Resolve `.` and `..` path segments.
- Retain query parameters exactly as provided, including ordering and tracking parameters.

Redirects are followed during fetch but do not change identity. If two selected canonical URLs redirect to the same final URL, they remain two documents.

## Document Processing

Documents are processed one at a time in discovery order.

### Fetch Contract

Both fetchers return the same representation:

```json
{
  "requested_url": "https://example.com/report",
  "final_url": "https://example.com/report",
  "fetcher": "crawl4ai",
  "fetched_at": "2026-12-01T14:30:52Z",
  "http_status": 200,
  "content_type": "text/html",
  "body_path": "ground_truth/pages/<document_id>.html",
  "error": null
}
```

The fetched body is stored byte-for-byte at `body_path`. Its extension follows the response content type. The representation is embedded in `document.json`.

### Fetch Failure and Fallback

A fetch fails when the fetcher raises an error, times out, receives HTTP `400` or above, or receives an empty body. Each fetcher is attempted once per document.

- Crawl4AI is tried first.
- If Crawl4AI fails, Bright Data is tried once.
- If both fail, the document is recorded as a fetch failure in `manifest.jsonl`, `document.json` records the failure, and no blocks or content are written.
- If either fetch succeeds, the raw page is stored and extraction proceeds.

### Extraction by Format

Extraction is selected by content type:

- `text/html` and `application/xhtml+xml` → Markdown, then ordered blocks.
- `application/pdf` → Docling, then ordered blocks.
- Anything else is an extraction failure.

HTML extraction preserves reading order, detects tables, and downloads images. PDF extraction uses Docling for structure, tables, and figures.

An image that cannot be persisted still produces an image block, but with `asset_path: null` and a non-null `error`. Extraction continues.

`content.md` is generated from the same blocks: text blocks become Markdown, table blocks become Markdown tables, and image blocks become Markdown image references with captions.

### Checkpoints and Resume

`document.json` is checkpointed after fetch and again after extraction. The manifest entry is appended only after the document reaches a terminal state.

Document processing requires `sources.jsonl`. If it does not exist, resume completes discovery first.

For each queued source:

- If its `document_id` already has a manifest entry, skip it, including recorded failures.
- If it has no manifest entry and `document.json` records a successful fetch whose raw page exists, reuse that page and run extraction without fetching again.
- Otherwise, process it from the fetch step.
- An existing raw page without a successful fetch record is inconsistent session state and a hard failure.

Silver outputs and the final `document.json` are written before the manifest entry. The manifest entry is the document completion marker.

## Naming Conventions

Identifiers combine a readable slug with a sortable or stable suffix. Slugs use lowercase ASCII letters and digits, with runs of other characters replaced by a single hyphen and leading/trailing hyphens removed. The slug alone is never a unique key.

### Sessions

```text
<utc-start>--<session-slug>--<run-suffix>
```

Example:

```text
20261201T143052Z--european-energy-market--7f3a9c21
```

- `utc-start` is the session start time in `YYYYMMDDTHHMMSSZ` format, making session IDs chronologically sortable.
- `session-slug` is derived from a required human-readable run label and truncated to 48 characters. `session.json` retains the original label and keyword inputs, including each phrase and URL limit.
- `run-suffix` is eight lowercase hexadecimal characters generated for the run, preventing collisions between otherwise identical sessions.

### Keywords

```text
<phrase-slug>--<phrase-hash>
```

- `phrase-slug` is derived from the exact phrase and truncated to 48 characters.
- `phrase-hash` is the first 16 lowercase hexadecimal characters of the SHA-256 hash of the trimmed phrase.
- Keyword IDs are deterministic across sessions.

### Documents

```text
<url-slug>--<url-hash>
```

For `https://example.com/investor/annual-report-2025.pdf`:

```text
example-com-investor-annual-report-2025--bc6379b010e3c921
```

- `url-slug` is derived from the canonical URL's host and path, truncated to 80 characters. It is for readability only.
- `url-hash` is the first 16 lowercase hexadecimal characters of the SHA-256 hash of the canonical URL. It provides the stable identity component.
- Document IDs are deterministic across sessions. The canonical URL is stored in `document.json` and `manifest.jsonl`; IDs do not need to be reversible.

Indexes should use the complete session, keyword, or document ID. URLs and hash suffixes may be indexed separately, but readable slugs must not be indexed as unique values.

## Artifact Schemas

Every artifact is JSON or JSONL with the fields shown here. Additional fields may be added without breaking consumers.

### `session.json`

```json
{
  "session_id": "20261201T143052Z--european-energy-market--7f3a9c21",
  "label": "European energy market",
  "started_at": "2026-12-01T14:30:52Z",
  "output_root": "sessions",
  "search": {
    "engine": "google",
    "locale": "en-US",
    "max_pages": 10
  },
  "keywords": [
    {
      "keyword_id": "european-energy-market-2026--c419b3c1449843a8",
      "phrase": "European energy market 2026",
      "url_limit": 2
    }
  ]
}
```

### `sources.jsonl`

One line per unique selected document, in discovery order. This file is written once after discovery and never changed:

```json
{"document_id":"example-com-report--b5dd7b3544e71e3f","canonical_url":"https://example.com/report","keyword_ids":["european-energy-market-2026--c419b3c1449843a8","eu-power-prices-2026--228a943cf237be92"],"discoveries":[{"keyword_id":"european-energy-market-2026--c419b3c1449843a8","serp_page":1,"position":2},{"keyword_id":"eu-power-prices-2026--228a943cf237be92","serp_page":2,"position":5}]}
```

### `document.json`

```json
{
  "document_id": "example-com-report--b5dd7b3544e71e3f",
  "canonical_url": "https://example.com/report",
  "discoveries": [
    {
      "keyword_id": "european-energy-market-2026--c419b3c1449843a8",
      "serp_page": 1,
      "position": 2
    },
    {
      "keyword_id": "eu-power-prices-2026--228a943cf237be92",
      "serp_page": 2,
      "position": 5
    }
  ],
  "ground_truth": {
    "page": "ground_truth/pages/example-com-report--b5dd7b3544e71e3f.pdf"
  },
  "fetch": {
    "requested_url": "https://example.com/report",
    "final_url": "https://example.com/report",
    "fetcher": "crawl4ai",
    "fetched_at": "2026-12-01T14:30:52Z",
    "http_status": 200,
    "content_type": "application/pdf",
    "body_path": "ground_truth/pages/example-com-report--b5dd7b3544e71e3f.pdf",
    "error": null
  },
  "extraction": {
    "status": "ok",
    "parser": "docling",
    "error": null
  },
  "created_at": "2026-12-01T14:31:02Z"
}
```

On a fetch failure, `ground_truth.page` is `null`, `fetch.error` is set, and `extraction.status` is `"skipped"`. On an extraction failure, the raw page remains and `extraction.status` is `"failed"`.

### `blocks.jsonl`

One block per line, in reading order. `block_id` is unique within the document.

Text block:

```json
{"block_id":"b0001","type":"text","text":"European power demand rose in 2026.","heading_level":2,"provenance":{"ground_truth":"ground_truth/pages/example-com-report--b5dd7b3544e71e3f.pdf","page":3}}
```

Table block:

```json
{"block_id":"b0002","type":"table","cells":[["Year","Capacity"],["2026","120 GW"]],"header_path":["Table 1"],"units":"GW","periods":["2026"],"footnotes":[],"provenance":{"ground_truth":"ground_truth/pages/example-com-report--b5dd7b3544e71e3f.pdf","page":4}}
```

Image block:

```json
{"block_id":"b0003","type":"image","asset_path":"assets/img-3f2a9c81.png","caption":"Installed capacity by year","alt_text":"Bar chart of installed capacity","nearby_text":"Figure 2. Installed capacity by year.","error":null,"provenance":{"ground_truth":"ground_truth/pages/example-com-report--b5dd7b3544e71e3f.pdf","page":5}}
```

`cells` preserves verbatim cell text. Parsed values, when present, are additional fields. `page` is the source page for PDFs and `null` for HTML.

### `manifest.jsonl`

One line per unique document, appended as each document finishes, in discovery order:

```json
{"document_id":"example-com-report--b5dd7b3544e71e3f","canonical_url":"https://example.com/report","keyword_ids":["european-energy-market-2026--c419b3c1449843a8","eu-power-prices-2026--228a943cf237be92"],"fetch_status":"ok","extraction_status":"ok","fetcher":"crawl4ai","silver_path":"silver/example-com-report--b5dd7b3544e71e3f","error":null}
```

- `keyword_ids` is deduplicated in first-discovery order.
- `fetch_status` is `"ok"` or `"failed"`.
- `extraction_status` is `"ok"`, `"failed"`, or `"skipped"`.
- `fetcher` is the fetcher that produced the stored page, or the last attempted fetcher when both failed.
- `error` is a short string or `null`.

## Failure and Write Semantics

- Raw pages and `sources.jsonl` are written once and never overwritten. SERP keyword files are atomically rewritten after each successful page; existing page responses are never changed.
- Each JSON or JSONL artifact is written to a temporary file and renamed into place, so a partially written file is never left as an artifact.
- `manifest.jsonl` is the exception: it is appended and flushed after each document so progress survives a session abort.
- Expected failures are per-document fetch and extraction failures. They are recorded in `document.json` and `manifest.jsonl`, and processing continues.
- Unexpected errors abort the session. The partial session directory is retained for inspection or resume.
- Discovery resumes from SERP keyword checkpoints. Document processing resumes after `sources.jsonl` has been written.
- A new run always creates a new session directory. Resume reuses the existing session ID and never starts a new run.

## Future Extensions

OCR/vision observations, LangExtract annotations, validators, enrichers, sheets, and social posts are optional future extensions rather than required output files.
