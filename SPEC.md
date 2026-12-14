## 1.0 Goal and Scope

The pipeline is a **file-based system for accumulating expansive LLM research material** from keyword-driven web sources. It is intended to be operated and debugged by the same developer who built it. No graphical user interface, interactive workflow, or polished user experience is required; any such conveniences are **(optional)**.

The pipeline turns keyword-driven web sources into per-session **silver bundles** of canonical, ordered content blocks. It preserves format-specific source evidence separately so every derived artifact can be traced back to the page and search result that produced it: rendered HTML for web pages and original PDF bytes for PDFs.

The complete core path is:

```text
run input
→ session initialization
→ SERP discovery
→ URL selection and deduplication
→ dual-fetch and format-specific ground-truth persistence
→ parse and normalize
→ ordered blocks and assets
→ bundle persistence and session indexing
→ session output
```

Version 1 supports HTML and PDF sources. Sheets, social posts, OCR, vision extraction, LangExtract annotations, and other enrichments are future extensions and are **(optional)**.

No user interaction is required between processing stages.

## 2.0 End-to-End Algorithm

The pipeline is a deterministic, resumable batch process.

### 2.1 Processing Order

1. Read and validate the run input.
2. Initialize or resume a session.
3. Discover SERP results and checkpoint each successful page.
4. Select and deduplicate unique URLs, then write the document queue.
5. For each queued document:
   1. Attempt the local Crawl4AI fetch.
   2. On local failure, attempt Crawl4AI through Bright Data Scraping Browser.
   3. On both failures, record the combined fetch failure and continue to the next document.
   4. On a Scraping Browser CDP authentication failure, abort the session as a hard configuration failure.
6. Parse and normalize each successfully fetched document by content type.
7. Extract ordered blocks and assets. Individual asset failures are recorded and do not stop extraction.
8. Persist the document bundle and append its terminal manifest entry.
9. Continue until the queue is exhausted, then emit the complete session directory as output.

### 2.2 Decisions

| ID | Decision | Outcomes |
|---|---|---|
| D1 | Input valid? | No → abort before discovery. |
| D2 | Keyword discovery complete? | Limit reached, provider exhausted, continue fetching, or hard failure. |
| D3 | Local fetch successful and usable? | No → attempt Bright Data Scraping Browser. |
| D4 | Scraping Browser fetch successful and usable? | No → terminal fetch failure. No ground-truth page is stored. CDP authentication failure → hard session failure. |
| D5 | Content type supported? | No → recorded extraction failure. |
| D6 | Extraction success? | No → recorded extraction failure. |
| D7 | Individual asset persistence success? | No → image block with `asset_path: null` and an error. |
| D8 | More queued documents? | Yes → next document. No → session output. |

The final output is the complete `sessions/<session_id>/` directory, not the manifest alone.

## 3.0 Block 1 — Run and Session Initialization

### 3.1 Boundary

**Inputs:**

- Run JSONC file.
- Optional output-root override.
- Environment credentials.
- Explicit resume target, when resuming.

**Outputs:**

- Validated and defaulted run configuration.
- `sessions/<session_id>/`.
- `session.json`.
- New or resumed session context.

Run JSONC example:

```jsonc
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

Run files accept JSONC comments and trailing commas.

`session.json` example:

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

### 3.2 Business Logic

This block owns:

- Reading and parsing the run file.
- Requiring `label`.
- Requiring a non-empty `keywords` array.
- Requiring each phrase.
- Requiring each `url_limit` to be a positive integer.
- Validating supplied search settings, including a positive integer `max_pages`.
- Rejecting duplicate phrases as a hard failure.
- Applying defaults: `google`, `en-US`, and `max_pages: 10`.
- Defaulting the output root to `sessions/`.
- Requiring `BRIGHTDATA_CDP_URL` for the fallback fetch path.
- Requiring `BRIGHTDATA_API_KEY` when the configured SERP provider needs it.
- Running Crawl4AI locally without a key.
- Connecting Crawl4AI to Bright Data Scraping Browser through the configured CDP endpoint on fallback.
- Treating Scraping Browser CDP authentication failure as a hard session failure rather than a per-document fetch failure.
- Keeping third-party crawler console output and advertising banners disabled; Silvermine emits the fetch status lines.
- Preventing credentials or CDP endpoints from being written to any artifact.
- Rejecting SERP organic result URLs containing userinfo before that SERP page is checkpointed; rejecting such URLs in canonicalization for all other callers.
- Completing input validation before discovery or SERP requests begin.
- Generating the session ID and keyword IDs before writing `session.json`.
- Writing `session.json` before discovery.
- Rejecting a new run that targets an existing session directory.
- Requiring resume to target an existing session explicitly.
- Reading the original inputs from `session.json` on resume rather than accepting modified keywords or limits.

Session ID format:

```text
<utc-start>--<session-slug>--<run-suffix>
```

- `utc-start` is the session start time in `YYYYMMDDTHHMMSSZ` format, making session IDs chronologically sortable.
- `session-slug` is derived from the run label and truncated to 48 characters.
- `run-suffix` is eight lowercase hexadecimal characters generated for the run, preventing collisions between otherwise identical sessions.

Keyword ID format:

```text
<phrase-slug>--<phrase-hash>
```

- `phrase-slug` is derived from the exact phrase and truncated to 48 characters.
- `phrase-hash` is the first 16 lowercase hexadecimal characters of the SHA-256 hash of the trimmed phrase.
- Keyword IDs are deterministic across sessions.

### 3.3 Checkpoints and Resume

- The session ID is generated at start and never changes.
- The session directory is created once per run.
- Starting a new run with an existing session directory is a hard failure.
- Resume must explicitly target that session.
- Resume keeps the same session ID and reads the original inputs from `session.json`.
- Block-specific checkpoint and resume behavior is defined in each processing block.

### 3.4 Suggested Tests (optional)

The following are suggestions only, not required acceptance criteria:

- Defaults.
- Missing or invalid inputs.
- Duplicate phrases.
- Existing session-directory rejection.
- Credentials and CDP endpoints excluded from artifacts.
- Resume using the original inputs.

## 4.0 Block 2 — SERP Discovery

### 4.1 Boundary

**Input:**

- Validated keyword and search configuration from `session.json`.

**Outputs:**

- `ground_truth/serp/<keyword_id>.json`.
- All successfully fetched provider page responses.
- `"in_progress"` or `"complete"` keyword status.

SERP keyword-file example:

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
    }
  ]
}
```

Each `response` preserves the provider payload unchanged. URLs remain in their page responses rather than being duplicated into a separate list.

### 4.2 Business Logic

This block owns:

- Sequential SERP page fetching.
- Considering URLs in provider result order.
- Fetching until enough unique canonical URLs are encountered or results are exhausted.
- Storing the complete final page even when it contains more URLs than needed.
- Storing all fetched pages in one keyword file.
- Leaving URLs inside page responses.
- Retrying SERP requests up to two times on transport errors and transient provider failures, for three attempts total.
- Waiting 2 seconds between SERP page requests to pace the provider; retry backoffs are not extended by this delay.
- Detecting provider-reported failures through `x-brd-*` response headers, which the direct API returns with outer HTTP 200 and often an empty body.
- Treating provider HTTP 429, 502, 503, and 504 as transient and waiting 15 seconds before retrying, per the provider's documented backoff minimum.
- Aborting the session after retries are exhausted.
- Hard-failing on a permanent provider-reported failure, an empty response body without provider error headers, or a malformed provider payload.
- Treating `max_pages` as a safety cap; reaching it before the URL limit or an empty provider page is a hard failure, including when the final page contains only duplicates or unusable URLs.

Canonicalization is defined here because Discovery is its first consumer:

- Trim surrounding whitespace.
- Lowercase the scheme and host.
- Remove the fragment.
- Remove default ports.
- Resolve `.` and `..` path segments.
- Retain query parameters exactly as provided, including ordering and tracking parameters.

URL Selection references this canonicalization definition.

### 4.3 Checkpoints and Resume

- Each keyword file has a `status` of `"in_progress"` or `"complete"`.
- Create or update the file atomically after every successful SERP page.
- Only successful responses are checkpointed.
- Mark the keyword `"complete"` when its URL limit is reached or results are exhausted.
- A response fetched but not checkpointed is requested again on resume.
- If `sources.jsonl` exists, discovery is already complete.
- Otherwise, read keywords from `session.json` in input order and skip keywords marked `"complete"`.
- A missing keyword file starts at page 1.
- An incomplete keyword continues at `pages.length + 1` after recomputing its unique canonical URLs from the stored responses.
- Write `sources.jsonl` after all keywords are complete.
- Pages fetched during different attempts retain their own `fetched_at` timestamps.
- Discovery does not attempt to provide an atomic snapshot of search results.

### 4.4 Suggested Tests (optional)

The following are suggestions only, not required acceptance criteria:

- Limit reached mid-page.
- Exhausted below the limit.
- Complete final-page storage.
- Retry behavior.
- Transient provider-failure retry and backoff.
- Pacing between page requests.
- Malformed or empty responses.
- `max_pages` hard failure.
- Checkpoint resume without duplicate fetches.

## 5.0 Block 3 — URL Selection and Queue Creation

### 5.1 Boundary

**Input:**

- Completed SERP keyword files.

**Outputs:**

- Immutable `sources.jsonl`.
- Unique selected documents in deterministic discovery order.

`sources.jsonl` example:

```json
{"document_id":"example-com-report--b5dd7b3544e71e3f","canonical_url":"https://example.com/report","keyword_ids":["european-energy-market-2026--c419b3c1449843a8","eu-power-prices-2026--228a943cf237be92"],"discoveries":[{"keyword_id":"european-energy-market-2026--c419b3c1449843a8","serp_page":1,"position":2},{"keyword_id":"eu-power-prices-2026--228a943cf237be92","serp_page":2,"position":5}]}
```

### 5.2 Business Logic

This block owns:

- Selecting the top `url_limit` unique canonical URLs per keyword.
- Ordering by input keyword, ascending SERP page, then ascending result position.
- Treating the first occurrence of a canonical URL as the selected discovery for that keyword.
- Ignoring later occurrences of the same URL within the same keyword and not counting them toward the limit.
- Ignoring non-HTTP(S) results for selection and limit counting while retaining them in SERP ground truth.
- Cross-keyword document deduplication.
- Retention of every selected discovery association.
- No backfill after cross-keyword deduplication; a later keyword simply keeps fewer unique documents.
- One fetch, parse, and silver bundle per unique canonical URL.
- Following redirects during fetch without changing document identity.

Document ID format:

```text
<url-slug>--<url-hash>
```

- `url-slug` is derived from the canonical URL’s host and path, truncated to 80 characters.
- `url-hash` is the first 16 lowercase hexadecimal characters of the SHA-256 hash of the canonical URL.
- Document IDs are deterministic across sessions.
- The canonical URL is stored in `document.json` and `manifest.jsonl`; IDs do not need to be reversible.

### 5.3 Suggested Tests (optional)

The following are suggestions only, not required acceptance criteria:

- Canonicalization.
- Ordering.
- Per-keyword deduplication.
- Cross-keyword deduplication.
- Retained discovery associations.
- No-backfill behavior.
- Non-HTTP(S) filtering.

## 6.0 Block 4 — Dual Fetch and Ground-Truth Persistence

### 6.1 Boundary

**Input:**

- One `sources.jsonl` record.

**Outputs:**

- Ground-truth page at `ground_truth/pages/<document_id>.<ext>` on success:
  - HTML and XHTML: rendered, post-JavaScript HTML returned by Crawl4AI.
  - PDF: original PDF bytes.
- Common fetch representation embedded in `document.json`.
- Fetch checkpoint in `document.json`.
- Terminal fetch-failure outcome when both fetch paths fail.

Common fetch representation:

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

For HTML and XHTML, `body_path` references the rendered HTML returned by Crawl4AI, not the original network response. For PDFs, `body_path` references the original PDF bytes. Valid `fetcher` values are `crawl4ai` and `brightdata_scraping_browser`.

When a failed path still has response metadata, `final_url`, `http_status`, and `content_type` retain that response while `body_path` remains null. When both paths fail, `fetch.error` combines each attempt in order, for example `crawl4ai: HTTP 403 | brightdata_scraping_browser: ...`, and `fetcher` identifies the last attempted path.

### 6.2 Business Logic

This block owns:

- Attempting local Crawl4AI first.
- Attempting Crawl4AI through Bright Data Scraping Browser once after local failure.
- One attempt per fetch path per document; the direct-download recovery described below re-requests the URL within the same fetch path and is not an additional attempt or fetcher.
- Reusing one local Crawl4AI crawler instance across the session and closing it when document processing ends, including on a hard failure.
- Opening one Bright Data Scraping Browser session per fallback document and closing it after that attempt, including on navigation failure; Scraping Browser sessions are limited to one domain.
- Recording provider navigation failures with their actionable protocol reason, without call logs or source-code context.
- Treating a Scraping Browser CDP authentication failure as a hard session failure: it affects every remaining document and must not be repeated per URL.
- Defining fetch failure for either path as a raised error, timeout, HTTP `400` or above, empty body, unusable rendered HTML, or detected anti-bot challenge.
- Detecting challenges from live interstitial elements or challenge script/iframe sources associated with Cloudflare, PerimeterX, DataDome, or CAPTCHA providers. Article text, provider links, and generic CAPTCHA widgets on an otherwise substantive page are not challenges.
- Recording an upstream structural rejection such as a response without a usable `<body>` as `unusable rendered HTML`, not as a confirmed anti-bot challenge.
- Preserving available response metadata on fetch failure and combining both attempt errors when both paths fail.
- Not persisting a failed local result before attempting the fallback.
- Storing rendered HTML unchanged at `body_path` for HTML and XHTML.
- Storing original PDF bytes unchanged at `body_path` for PDFs.
- Determining the ground-truth extension from the response content type.
- Persisting the downloaded PDF response rather than a browser PDF-viewer HTML page.
- Issuing the browser-side PDF recovery request only when the browser is displaying a PDF; ordinary HTML pages are not requested a second time.
- Recovering direct-download navigations (responses the browser converts to file downloads, such as a PDF served with `Content-Disposition: attachment`) within the failing fetch path: when navigation fails specifically because a download started, that path re-requests the URL through the same browser and captures the resulting download — Playwright's download capture locally, the Scraping Browser's download capture remotely — then stores the downloaded bytes. Recovery is PDF-only and introduces no new fetcher.
- Validating recovered downloads strictly: a non-empty body beginning with `%PDF-` and a content type of `application/pdf` or a generic binary type such as `binary/octet-stream`. A generic binary content type is normalized to `application/pdf` in the common fetch representation. Local recovery additionally requires the captured navigation response's HTTP status below `400`; the Scraping Browser's download capture exposes no HTTP status, so its fetch record stores `http_status: null`.
- Never accepting a downloaded HTML or XHTML response as rendered HTML; a direct download other than a validated PDF is a fetch failure of that path, and a failed recovery follows the normal fallback order.
- Following redirects without changing canonical identity.
- Treating two selected canonical URLs that redirect to the same final URL as two separate documents.
- Producing a common representation so downstream processing is provider-independent.
- Processing documents one at a time in deterministic discovery order.

The original network HTML is not stored alongside rendered HTML in Version 1.

When both fetch paths fail:

- `ground_truth.page` is `null`.
- `fetch.error` is set.
- Extraction is `"skipped"`.
- No blocks, Markdown content, or assets are produced.
- The final persistence block records the terminal manifest outcome.

### 6.3 Checkpoints and Resume

- Checkpoint `document.json` after a successful fetch and after a terminal fetch failure.
- Appending no manifest entry for a document interrupted by a hard CDP authentication failure; earlier completed entries remain valid for resume.
- Skip documents already present in the manifest.
- Reuse an existing ground-truth page when `document.json` records a successful fetch.
- Treat an existing ground-truth page without a successful fetch record as inconsistent state and a hard failure.
- Requiring `sources.jsonl` for document processing. If it does not exist, resume completes discovery first.

### 6.4 Suggested Tests (optional)

The following are suggestions only, not required acceptance criteria:

- Local fetch success.
- Scraping Browser fallback success.
- Challenge markup triggering fallback.
- Substantive pages with secondary CAPTCHA widgets not triggering fallback.
- Both-fetch-path failure.
- Combined dual-fetch errors.
- Local crawler reuse across documents and cleanup on hard failure.
- One Scraping Browser session per fallback document.
- CDP authentication failure aborting the session.
- Concise provider navigation errors.
- One network request for ordinary HTML pages.
- Timeout, HTTP status, and empty-body handling.
- Rendered-HTML preservation.
- PDF byte preservation.
- Browser PDF-viewer avoidance.
- Direct-download PDF recovery.
- Rejected non-PDF downloads.
- Redirect identity.
- Ground-truth page reuse.
- Inconsistent-state failure.

## 7.0 Block 5 — Parse and Normalize

### 7.1 Boundary

**Input:**

- Successful fetch metadata.
- Stored rendered HTML for HTML and XHTML.
- Stored original PDF bytes for PDFs.

**Outputs:**

- Crawl4AI normalized HTML representation.
- Docling normalized PDF representation.
- Ground-truth provenance needed by block extraction.
- Recorded extraction failure for unsupported content types.

The parse result is a logical, potentially in-memory boundary, not a required persisted artifact. It must retain enough structure and provenance to support ordered text, table, and image extraction.

### 7.2 Business Logic

This block owns:

- Routing `text/html` and `application/xhtml+xml` to Crawl4AI HTML cleanup, Markdown generation, table extraction, and media discovery.
- Routing `application/pdf` to Docling.
- Treating all other content types as extraction failures.
- Preserving reading order, detecting tables, and supporting image download from rendered HTML.
- Using Docling for PDF structure, tables, and figures.
- Using one normalization route per content type in Version 1: Crawl4AI for HTML and XHTML, Docling for PDF.
- Treating Crawl4AI Markdown as an intermediate representation rather than the final `content.md`.
- Retaining the ground-truth page after extraction failure.
- Setting extraction status to `"failed"` on unsupported content types.
- Continuing with the next document after a recorded extraction failure.

### 7.3 Suggested Tests (optional)

The following are suggestions only, not required acceptance criteria:

- Rendered-HTML normalization.
- XHTML normalization.
- PDF normalization.
- Unsupported content-type routing.
- Single-parser routing per content type.
- Ground-truth retention after extraction failure.

## 8.0 Block 6 — Ordered Block and Asset Extraction

### 8.1 Boundary

**Input:**

- Crawl4AI or Docling normalized output.
- Ground-truth page reference.

**Outputs:**

- Ordered text, table, and image block records.
- Exported or downloaded assets under the document’s `assets/` directory.
- Bundle-relative asset references.
- Extraction status and per-image errors.

Text block example:

```json
{"block_id":"b0001","type":"text","text":"European power demand rose in 2026.","heading_level":2,"provenance":{"ground_truth":"ground_truth/pages/example-com-report--b5dd7b354e71e3f.pdf","page":3}}
```

Table block example:

```json
{"block_id":"b0002","type":"table","cells":[["Year","Capacity"],["2026","120 GW"]],"header_path":["Table 1"],"units":"GW","periods":["2026"],"footnotes":[],"provenance":{"ground_truth":"ground_truth/pages/example-com-report--b5dd7b354e71e3f.pdf","page":4}}
```

Image block example:

```json
{"block_id":"b0003","type":"image","asset_path":"assets/img-3f2a9c81.png","caption":"Installed capacity by year","alt_text":"Bar chart of installed capacity","nearby_text":"Figure 2. Installed capacity by year.","error":null,"provenance":{"ground_truth":"ground_truth/pages/example-com-report--b5dd7b354e71e3f.pdf","page":5}}
```

### 8.2 Business Logic

This block owns:

- Reading order across mixed text, table, and image content.
- Ordering blocks by source position when Crawl4AI emits tables and media separately from text.
- Mapping Crawl4AI normalized HTML and Docling normalized PDF output into canonical blocks.
- Treating Crawl4AI and Docling output as intermediate representations rather than canonical blocks.
- Document-unique `block_id` values.
- Verbatim table cells.
- Header paths, units, periods, footnotes, and provenance derived during canonical mapping; neither library is assumed to provide every field directly.
- Units derived only from one consistent explicit annotation or numeric-cell suffix; absent, ambiguous, or mixed units remain `null` rather than being guessed.
- Periods derived from recognized standalone years in captions, headers, and period-labelled columns, preserving source order and removing duplicates.
- Using Crawl4AI media discovery for HTML image candidates and Docling figures for PDF image candidates.
- Image captions, alt text, nearby text, and provenance.
- PDF source page numbers and `null` page numbers for HTML.
- No duplicate asset copy under `ground_truth/`.
- Image persistence failure producing an image block with `asset_path: null` and a non-null `error`.
- Continuing extraction after an individual image failure.

Parsed table values are **(optional)** additional enrichment. Verbatim cells remain required; parsed-value extraction is not a Version 1 requirement.

### 8.3 Suggested Tests (optional)

The following are suggestions only, not required acceptance criteria:

- Mixed-block reading order.
- Separate-output source-position ordering.
- Block ID uniqueness.
- Table-cell preservation.
- Image provenance.
- Asset path correctness.
- Nonterminal image persistence failure.

## 9.0 Block 7 — Bundle Persistence and Session Output

### 9.1 Boundary

**Inputs:**

- Discovery associations.
- Fetch result or failure.
- Extraction result or failure.
- Ordered blocks and assets when extraction succeeds.

**Outputs:**

- Complete `sessions/<session_id>/` tree.
- `document.json` for every selected document.
- `blocks.jsonl`, `content.md`, and `assets/` only when extraction succeeds.
- One terminal `manifest.jsonl` entry per unique document.

Output tree:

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

`content.md`, `blocks.jsonl`, and `assets/` are present only when extraction succeeds.

For HTML and XHTML, `ground_truth.page` records rendered HTML. For PDFs, it records original PDF bytes. Valid `fetcher` values are `crawl4ai` and `brightdata_scraping_browser`; valid `parser` values are `crawl4ai` and `docling`.

`document.json` example:

```json
{
  "document_id": "example-com-report--b5dd7b354e71e3f",
  "canonical_url": "https://example.com/report",
  "discoveries": [
    {
      "keyword_id": "european-energy-market-2026--c419b3c1449843a8",
      "serp_page": 1,
      "position": 2
    }
  ],
  "ground_truth": {
    "page": "ground_truth/pages/example-com-report--b5dd7b354e71e3f.pdf"
  },
  "fetch": {
    "requested_url": "https://example.com/report",
    "final_url": "https://example.com/report",
    "fetcher": "crawl4ai",
    "fetched_at": "2026-12-01T14:30:52Z",
    "http_status": 200,
    "content_type": "application/pdf",
    "body_path": "ground_truth/pages/example-com-report--b5dd7b354e71e3f.pdf",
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

On a fetch failure, `ground_truth.page` is `null`, `fetch.error` is set, and `extraction.status` is `"skipped"`. On an extraction failure, the ground-truth page remains and `extraction.status` is `"failed"`.

`manifest.jsonl` example:

```json
{"document_id":"example-com-report--b5dd7b354e71e3f","canonical_url":"https://example.com/report","keyword_ids":["european-energy-market-2026--c419b3c1449843a8","eu-power-prices-2026--228a943cf237be92"],"fetch_status":"ok","extraction_status":"ok","fetcher":"crawl4ai","silver_path":"silver/example-com-report--b5dd7b354e71e3f","error":null}
```

### 9.2 Business Logic

This block owns:

- Generating `content.md` exclusively from canonical blocks, not directly from Crawl4AI Markdown.
- Rendering text blocks as Markdown.
- Rendering table blocks as Markdown tables.
- Rendering image blocks as Markdown image references with captions.
- Ensuring `content.md` is not an independent source of content.
- Writing silver outputs and the final `document.json` before the manifest entry.
- Appending and flushing `manifest.jsonl` after each terminal document.
- Ordering manifest entries by deterministic discovery order.
- Recording expected fetch and extraction failures without stopping other documents.
- Skipping completed manifest entries on resume, including recorded failures.
- Treating the manifest entry as the document completion marker.
- Treating the complete session directory as the system output after queued processing.

### 9.3 Suggested Tests (optional)

The following are suggestions only, not required acceptance criteria:

- Successful bundle shape.
- Fetch-failure artifacts.
- Extraction-failure artifacts.
- Markdown derivation.
- Manifest ordering.
- Completion-marker behavior.
- Resume skipping.

## 10.0 Shared Write and Identifier Invariants

- Ground-truth pages and `sources.jsonl` are written once and never overwritten.
- Ground-truth immutability means rendered HTML for HTML and XHTML, and original PDF bytes for PDFs.
- SERP keyword files are atomically rewritten after each successful page; existing page responses are never changed.
- Each JSON or JSONL artifact is written to a temporary file and renamed into place, so a partially written file is never left as an artifact.
- `manifest.jsonl` is the exception: it is appended and flushed after each document so progress survives a session abort.
- Unexpected errors abort the session. The partial session directory is retained for inspection or resume.
- A new run always creates a new session directory.
- Resume reuses the existing session ID and never starts a new run.
- Additional artifact fields may be added without breaking consumers.
- Slugs use lowercase ASCII letters and digits, with runs of other characters replaced by a single hyphen and leading/trailing hyphens removed.
- Indexes should use the complete session, keyword, or document ID.
- URLs and hash suffixes may be indexed separately, but readable slugs must not be indexed as unique values.
- Block-specific checkpoint and resume algorithms are not repeated here.

## 11.0 Future Extensions (optional)

The following extensions are **(optional)** and are not part of Version 1 implementation scope:

### 11.1 Future Data Extensions (optional)

- OCR and vision observations.
- LangExtract annotations.
- Validators and enrichers.
- Sheets.
- Social posts.
- Additional source formats.

### 11.2 Future Retrieval Extensions (optional)

- Direct Web Unlocker API fallback using `render=true`, followed by Crawl4AI raw-HTML processing.
- Storing the original network HTML alongside rendered HTML.

### 11.3 Developer UX Conveniences (optional)

The following conveniences are **(optional)** and may not displace required loud failures, manifest records, checkpoints, or debugging artifacts:

- Graphical or web UI.
- Interactive prompts or setup wizards.
- Progress bars or live dashboards.
- Polished CLI presentation.
- Human-friendly summary reports beyond required artifacts.
- Convenience commands or output formatting.

None of the items in this section are required for Version 1.
