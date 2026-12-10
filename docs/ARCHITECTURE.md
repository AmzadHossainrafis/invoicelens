# InvoiceLens architecture

## System overview

```mermaid
flowchart LR
    U([Browser]) --> W["web: Next.js 16<br/>:3000<br/>server-side proxy adds API key"]
    W --> A["api: FastAPI<br/>:8000"]
    A -- "original file" --> FS[("uploads volume")]
    A -- "metadata, results, search" --> PG[("PostgreSQL 16<br/>+ pgvector, pg_trgm")]
    A -- "enqueue job" --> R[("Redis<br/>RQ queue, locks")]
    R --> WK["worker x2: RQ<br/>extraction pipeline"]
    WK --> FS
    WK --> PG
    WK -- "text / page images / headers" --> G{{"Gemini API<br/>2.5 Flash + embedding-001"}}
    WK -. "only when Gemini fails" .-> C{{"Claude API<br/>Haiku 5.5 (fallback)"}}
    A -- "query embedding" --> G
    M["maintenance loop<br/>every 20 s"] --> PG
    M -- "re-queue lost jobs" --> R
    M -- "backfill embeddings" --> G
    P[("Prometheus<br/>:9090")] -. "scrape /metrics" .-> A
    P -. "VM usage" .-> NE["node-exporter"]
    P -. "container CPU, memory" .-> CE["container-exporter"]
    GF["Grafana<br/>:3001"] --> P
    GF -. "alert emails" .-> E([SMTP])
```

| Service | Role |
|---|---|
| `web` | Next.js UI: upload, documents, invoice review/correction, search. Every browser call goes to its own `/api/*` route, which forwards an allow-listed set of paths to the API and adds the `X-API-Key` header on the server, so the key never reaches the browser. |
| `api` | FastAPI REST API. Validates and stores uploads, enqueues work, serves results, search, corrections and page images. Never does heavy work in the request. |
| `worker` (2 replicas) | Runs the processing pipeline for one document per job. Scale with `docker compose up --scale worker=N`. |
| `maintenance` | Recovers documents whose worker died, gives up after 3 interrupted attempts, and fills in search embeddings skipped during an embedding outage. |
| `db` | PostgreSQL 16 with `pgvector` (semantic search) and `pg_trgm` (fuzzy keyword search). |
| `redis` | RQ job queue, per-document processing locks with heartbeat, embedding-quota cooldown flag, worker metric counters. |
| `prometheus`, `grafana` | Metrics and dashboards: API endpoint hits, VM and container usage, pipeline state, AI calls, failures and tokens. Grafana emails an alert when Gemini fails. See [MONITORING.md](MONITORING.md). |
| `node-exporter`, `container-exporter` | VM (host) metrics, and CPU and memory per container, for Prometheus. |

All ports are bound to `127.0.0.1` only.

## Technology choices

The brief suggested React/Next.js, Node.js/NestJS, Python OCR tools, pandas/openpyxl, an LLM API, PostgreSQL or MongoDB, Redis/BullMQ and a vector database. What was used, and why:

| Need | Suggested | Used | Why |
|---|---|---|---|
| Frontend | React/Next.js | **Next.js 16 (React)** | As suggested. Its server-side routes also act as a proxy, so the API key never reaches the browser. |
| Backend API | Node.js/NestJS | **Python, FastAPI** | OCR (Tesseract, OpenCV), PDF (PyMuPDF) and spreadsheets (pandas, openpyxl) are Python libraries. One language for the API and the pipeline means no second service or cross-language queue. FastAPI gives typed request validation and OpenAPI docs (`/docs`) for free. |
| OCR and files | Python OCR tools, pandas/openpyxl | **Tesseract, OpenCV, PyMuPDF, pandas, openpyxl, xlrd** | As suggested. PyMuPDF reads a PDF's text layer directly, so OCR runs only on scanned pages. OpenCV grades image quality. |
| LLM | an LLM API | **Gemini 2.5 Flash**, with **Claude Haiku 5.5** as fallback | Gemini: JSON-schema output, image input, fast and cheap per page, and a free tier for development. Claude answers the same request when Gemini fails, so an outage or a used-up quota does not stop processing. |
| Database | PostgreSQL or MongoDB | **PostgreSQL 16** | Invoices, line items, issues and history are relational, and corrections need transactions. `pg_trgm` gives fuzzy keyword search. |
| Queue | Redis/BullMQ | **Redis + RQ** | BullMQ is for Node.js. RQ is the Python equivalent on the same Redis: retries with delays, a scheduler and job registries. Redis also holds the per-document locks and the shared metric counters. |
| Vector database | a vector database | **pgvector** (in PostgreSQL) | Vectors sit next to the invoices they describe, so hybrid search (keywords + vectors + filters) is one SQL query and one transaction, with nothing to keep in sync. At this scale (thousands to millions of rows, with an HNSW index) a separate vector database would add a service without making search better. |
| Monitoring | — | **Prometheus, Grafana** | Standard, self-hosted, and provisioned from files in the repository. |

## Monitoring

Prometheus scrapes the API's `/metrics`, node-exporter (VM usage) and a small container exporter. Grafana shows them on a ready-made dashboard. Worker counters (Gemini calls, documents processed) go through Redis, because RQ forks a process per job. See [MONITORING.md](MONITORING.md).

## Upload guardrails

Every uploaded file passes three checks before it is stored and queued, so a file that can't be processed is refused at once with its reason, instead of failing later in a worker.

**Unsupported files** (`app/extraction/filetypes.py`), checked first:

- *By name*: only `.pdf .jpg .jpeg .png .tif .tiff .xlsx .xls .csv` are accepted. Other extensions get what the file is and what to do, e.g. "`.heic` files (an iPhone HEIC photo) aren't supported. Export it as JPEG…". The web app applies the same rule before uploading, since drag and drop ignores the file input's `accept` list.
- *By content*, whatever the name: the first 4 KB (and, for ZIP and OLE containers, the parts inside) are matched against formats that must never be processed. Refused: Windows/Linux/macOS programs, scripts (`#!`), HTML, SVG, XML, RTF, PostScript and email files, GIF/BMP/WebP/HEIC/AVIF/JPEG 2000 images, videos, ZIP/RAR/7z/gzip archives, Word/PowerPoint/OpenDocument files, `.xlsb`, workbooks with macros (`vbaProject.bin`, `_VBA_PROJECT`), password-protected Office files (`EncryptedPackage`) and Outlook `.msg` files. Without this, a text file named `.csv` (an HTML page, a shell script) was parsed as CSV, and a `.doc` or password-protected workbook named `.xls` was reported as "corrupted".
- Content that matches nothing says so: "The file's content is not a PDF, although its name ends in .pdf."
- A supported file under another supported name (a PDF named `.png`) is processed as what it is, with a warning.

**Integrity** (`app/extraction/integrity.py`): the file is opened as what its bytes say it is.

| Type | Refused when |
|---|---|
| PDF | it can't be opened, is password-protected, has no pages, or its first/last page can't be read. A truncated file MuPDF can repair is accepted with a warning. |
| JPG / PNG / TIFF | the structure check (`verify`) or decoding every frame fails (truncated, damaged), or it has too many pixels |
| XLSX | it is not a valid ZIP, a part fails its CRC check, it has no `xl/workbook.xml` (e.g. a renamed `.docx`), or openpyxl can't open it |
| XLS / CSV | xlrd can't open it; the CSV contains binary data, can't be parsed or has no data rows |

**Image quality** (`app/extraction/quality.py`, OpenCV): each image, TIFF frame and OCR'd PDF page is scaled to 1000 px on its long side and measured.

| Measure | Unusable | Poor | Good scans in the eval set |
|---|---|---|---|
| Edge strength (99.5th percentile of the Sobel gradient) | < 15 blank; < 40 writing invisible | < 180 low contrast | 327 – 668 |
| Sharpness (variance of the Laplacian) | < 3 with edges < 160 | < 50 blurry | 94 – 1256 |
| Brightness (mean grey) | < 25 | < 80 too dark | 163 – 255 |
| Size | < 0.06 MP | < 0.25 MP | ≥ 0.49 MP |

The grey-level spread is not used for contrast: a clean, sparse page scores like a washed-out one. Thresholds come from the evaluation images and damaged copies of them; the two deliberately poor photos grade `poor` (sharpness 12–14), every other image `good`.

What a grade does: an uploaded image that is blank or unusable is **refused**, with the reasons; a multi-page TIFF only if no page is readable. `poor` images are **accepted with a warning** in the upload response, and every invoice on a poor or unusable page gets `IMAGE_QUALITY` (error), so it goes to review. Blank pages (e.g. separators in a scanned PDF) are skipped: no OCR, no Gemini call.

## Processing pipeline

```mermaid
flowchart TD
    UP["POST /documents"] --> V{"extension allowed, size ≤ 50 MB,<br/>magic bytes match, file opens intact,<br/>image readable (OpenCV grade)?"}
    V -- no --> REJ["rejected at upload<br/>(clear message)"]
    V -- yes --> Q["stored + sha256<br/>status = queued<br/>job enqueued"]
    Q --> L["worker takes Redis lock<br/>(heartbeat every 15 s)"]
    L --> X["1 · page extraction (generator, page by page)"]
    X --> X1["PDF: text layer,<br/>words rebuilt into rows"]
    X --> X2["PDF page with < 40 chars<br/>or image: OpenCV clean-up<br/>+ Tesseract OCR"]
    X --> X3["XLSX / XLS / CSV:<br/>every sheet as a table"]
    X1 & X2 --> IC{"invoice check:<br/>is it an invoice?"}
    IC -- "clearly not" --> NI["status = not_invoice<br/>(the user is told why)"]
    IC -- "yes, or unsure" --> AI["2 · AI field extraction"]
    X3 --> AI
    AI --> T["text pages → Gemini, chunks of<br/>≤ 30k chars / 10 pages, JSON schema,<br/>temperature 0"]
    AI --> VI["OCR pages with confidence < 0.90<br/>→ Gemini vision on page images"]
    AI --> SH["tables → header mapping<br/>(synonyms, else Gemini on headers only);<br/>rows read by pandas"]
    T & VI & SH --> N["3 · normalise numbers, dates, currency<br/>4 · grounding: every value must appear<br/>in the source text"]
    N --> VAL["5 · validation rules<br/>(missing, numeric, arithmetic, dates, confidence)"]
    VAL --> S["save invoices, line items, issues"]
    S --> CC["6 · cross-check against all stored invoices<br/>(Postgres advisory lock)"]
    CC --> E["7 · embeddings for semantic search<br/>(failure is non-fatal)"]
    E --> DONE["status = completed / needs_review"]
    X -- "unreadable file" --> F["status = failed<br/>(no retry; Reprocess available)"]
    AI -- "API error" --> RT["RQ retry (2×), then failed"]
```

### Why each stage looks the way it does

- **An invoice check before extraction** (`ai/classifier.py`). One small Gemini call sees the first page plus the four pages with the most billing words, so an invoice behind a cover letter or deep in a long file is still found. Users can't override the answer, so the check leans towards "yes": it stops a document only when the model says no invoice is present, names a known other type, and is at least `INVOICE_CHECK_CONFIDENCE` sure. A scan must also fail after a look at its page images, because bad OCR can disguise a real invoice. If the check fails, or pages are damaged, extraction runs as usual. A spreadsheet is checked only when column mapping finds no invoices. Stopped documents are not embedded and don't appear in search.
- **Text layer first, OCR only where needed.** A digital PDF page has exact text, so OCR there would only add errors and time. OCR runs per page, only when a page has fewer than 40 characters, so mixed PDFs work.
- **Word-level layout for PDFs.** The text is rebuilt from word boxes: rows by vertical centre, left to right, wide gaps kept as column breaks. PyMuPDF's own sorted output merged a right-column line into a slightly lower left-column line, producing `2024-70163VAT Reg:` and a wrong invoice number. A regression test covers this.
- **The LLM only reads, it never decides alone.** Gemini returns JSON against a fixed schema at temperature 0, with a prompt that forbids guessing or computing values. Every value is then **grounded**: invoice numbers, amounts and names must appear in the source text (amounts in any common format: `1,250.00`, `1.250,00`, `1250`). A value that cannot be found gets an error (`NOT_FOUND_IN_SOURCE`) and confidence ≤ 0.3. The invoice goes to review instead of being stored silently.
- **Vision fallback for poor scans.** If OCR confidence on a page is below 0.90, the page image itself goes to Gemini (four pages per call). OCR noise cannot ground those values, so they are capped at 0.6 confidence and marked `READ_FROM_IMAGE`. If OCR confidence is below 0.6, nothing has verified the values at all, so the issue becomes an error and the invoice needs review. In the evaluation, very poor photos produced confidently wrong digits.
- **Spreadsheets are not sent row by row to the LLM.** Column headers are mapped by a synonym list. Only unusual headers go to Gemini, with the headers and five sample rows, and the response may only name columns that exist. pandas reads all the rows, so 10,000 rows cost one LLM call or none.
- **Large documents.** Pages are read through a generator. Text is chunked (≤ 30k characters or 10 pages per call, up to 3 calls in parallel). An invoice split across a chunk boundary is merged afterwards. A 60-page test PDF with 30 two-page invoices takes about 47 s.
- **Validation is plain code, not AI.** Rules are pure functions, unit-tested without a database. The amount tolerance is absolute (0.02 per added term), not relative, because a relative tolerance hid a 15.00 error on a 57,697.00 invoice.
- **Cross-verification** matches invoices by normalised invoice number across every document: PDF↔PDF, PDF↔Excel and scan↔Excel. It produces `DUPLICATE_INVOICE` (same number and supplier in two documents), `CROSS_MISMATCH` (same invoice, different amounts or dates; the message names both values) or `CROSS_VERIFIED`. A Postgres advisory lock serialises cross-checks, so two copies processed at the same moment still flag each other.

### Reliability

| Failure | What happens |
|---|---|
| Corrupted, password-protected, unknown or empty file | Refused at upload by the integrity check (`app/extraction/integrity.py`), with a readable reason; nothing is stored or queued. A truncated PDF that MuPDF can repair is accepted with a warning and flagged `SOURCE_FILE_DAMAGED`. No server paths leak. |
| Unreadable or poor image | Graded by OpenCV (`app/extraction/quality.py`) at upload and again for every OCR'd page. Unreadable images are refused at upload; poor ones are accepted with a warning and their invoices get `IMAGE_QUALITY` (error). Blank pages are neither OCR'd nor sent to Gemini. |
| PDF damaged but repairable (e.g. truncated download) | MuPDF repairs it. The invoices are kept but get `SOURCE_FILE_DAMAGED` (error), so a person checks them. |
| Any AI/API failure, as seen by users | Users see only "Processing failed" (documents) or "Semantic search failed" (search). Quota, status codes and model details are written to the server log, never to API responses or the processing history. Bad-file reasons such as "PDF is password-protected" are still shown, because they help the user. |
| Gemini error, timeout (120 s) or rate limit | Up to 5 attempts with exponential backoff and jitter, then an RQ retry (2×, after 10 s and 60 s; the document shows `queued` meanwhile and Reprocess is refused), then `failed`. **Reprocess** and **Reprocess all failed** re-run it. |
| Gemini fails and `ANTHROPIC_API_KEY` is set | After `GEMINI_ATTEMPTS_BEFORE_FALLBACK` tries (2; a used-up quota at once), the same request (prompt, page images, JSON schema) goes to Claude (`app/ai/fallback.py`). Its answer goes through the same grounding and validation. If Claude fails too, the Gemini error stands and the rows below apply. Either way Grafana emails an alert. |
| Daily generation quota exhausted (429 with a retry delay of hours), no fallback | No pointless retries: the document fails within seconds. **Reprocess failed** re-runs everything once the quota resets. The SDK's own hidden retries are disabled, so one quota-aware retry policy applies. |
| Embedding quota exhausted (429) | One quick retry. Then a 5-minute cooldown flag in Redis, shared by all workers, makes later documents skip embedding immediately. The maintenance loop backfills the missing vectors afterwards. Keyword search keeps working meanwhile. |
| Worker killed mid-document | The document lock expires within 60 s (it has no heartbeat any more). The maintenance loop re-queues the document and gives up after 3 interrupted attempts. |
| Same document processed twice at once | Prevented by the per-document Redis lock. Reprocessing is idempotent: old results are replaced, not duplicated. |
| One page throws | Only that page is marked `error`. The rest of the document is processed. |

## Database schema

```mermaid
erDiagram
    users ||--o{ memberships : "belongs to"
    workspaces ||--o{ memberships : "has"
    users ||--o{ auth_sessions : "signed in"
    workspaces ||--o{ documents : "owns"
    users |o--o{ documents : "uploaded"
    documents ||--o{ document_pages : "has"
    documents ||--o{ invoices : "contains"
    documents ||--o{ processing_events : "history"
    invoices ||--o{ line_items : "has"
    invoices ||--o{ validation_issues : "has"
    invoices |o--o{ validation_issues : "related (cross-check)"

    users {
        varchar id PK "uuid"
        varchar email "unique, lower-case"
        varchar name
        varchar password_hash "argon2id"
        bool is_active
        timestamptz created_at
    }
    workspaces {
        varchar id PK "uuid"
        varchar name
        timestamptz created_at
    }
    memberships {
        int id PK
        varchar workspace_id FK
        varchar user_id FK
        varchar role "owner | admin | member | viewer"
        timestamptz created_at
    }
    auth_sessions {
        varchar token_hash PK "sha256 of the token"
        varchar user_id FK
        varchar workspace_id FK "current workspace"
        timestamptz expires_at
        timestamptz last_seen_at
    }
    documents {
        varchar id PK "uuid"
        varchar workspace_id FK "the tenant"
        varchar uploaded_by FK "user"
        varchar filename "original name"
        varchar stored_path "never sent to clients"
        varchar file_type "pdf | image | xlsx | xls | csv"
        int size_bytes
        varchar sha256 "exact-duplicate detection"
        varchar status "queued | processing | extracting_fields | completed | needs_review | not_invoice | failed"
        text error
        varchar document_type "what the invoice check took it for"
        int page_count
        int attempts
        varchar job_id "current RQ job, for lost-job recovery"
        int processing_ms
        timestamptz created_at
        timestamptz updated_at
    }
    document_pages {
        int id PK
        varchar document_id FK
        varchar workspace_id FK "copied from the document"
        int page_no "sheet index for spreadsheets"
        varchar label "sheet name, REPAIRED, page error"
        text text "extracted text"
        varchar method "text | ocr | table | error"
        float ocr_confidence
        json tables "spreadsheet rows"
        vector embedding "768-d, HNSW cosine"
        tsvector tsv "generated, GIN index"
    }
    invoices {
        varchar id PK
        varchar document_id FK
        varchar workspace_id FK "copied from the document"
        int page_start
        int page_end
        varchar invoice_number
        varchar invoice_number_norm "cross-check key"
        varchar source "llm | vision | spreadsheet"
        varchar invoice_date "ISO date"
        varchar supplier_name
        varchar customer_name
        numeric subtotal
        numeric tax
        numeric total
        varchar currency "ISO 4217"
        json confidence "per field 0..1"
        json raw_llm "model output before normalisation"
        bool needs_review
        bool corrected
        bool approved
        vector embedding "768-d, HNSW cosine"
        timestamptz created_at
    }
    line_items {
        int id PK
        varchar invoice_id FK
        int position
        text description
        numeric quantity
        numeric unit_price
        numeric amount
    }
    validation_issues {
        int id PK
        varchar invoice_id FK
        varchar code "e.g. TOTAL_MISMATCH"
        varchar field
        varchar severity "error | warning | info"
        text message
        varchar related_invoice_id FK "other invoice in a cross-check"
    }
    processing_events {
        int id PK
        varchar document_id FK
        varchar event "status_change, correction, approved, retry, ..."
        varchar user_id FK "who, when a person did it"
        json detail "before/after values, notes, errors"
        timestamptz created_at
    }
```

Indexes:
- B-tree on status, sha256, foreign keys, `invoice_number_norm`, supplier and customer.
- `(workspace_id, invoice_number_norm)` and `(workspace_id, sha256)`: duplicate and cross-document checks look up within one workspace.
- GIN on the generated `tsv` column (full-text search).
- GIN trigram on invoice number, supplier and customer, so partial-match `ILIKE` stays fast.
- HNSW (cosine) on both embedding columns.

Every correction stores before and after values plus the note in `processing_events`. Re-validation then re-runs the rules and cross-checks for that invoice and the invoices it is related to.

### Validation codes

| Code | Severity | Meaning |
|---|---|---|
| `MISSING_FIELD` | error for number, date, supplier and total; warning for the rest | Field not present |
| `TOTAL_MISMATCH` | error | subtotal + tax ≠ total |
| `LINE_ITEM_MISMATCH` | error | quantity × unit price ≠ line amount |
| `LINE_ITEMS_SUBTOTAL_MISMATCH` / `LINE_ITEMS_TOTAL_MISMATCH` | error | Sum of lines ≠ subtotal (or total when there is no subtotal) |
| `TAX_EXCEEDS_SUBTOTAL` | error | Tax larger than subtotal |
| `INVALID_DATE` | error | Date could not be parsed |
| `NOT_FOUND_IN_SOURCE` | error | Extracted value does not appear in the document (possible hallucination) |
| `SOURCE_FILE_DAMAGED` | error | File was repaired; content may be incomplete |
| `READ_FROM_IMAGE` | info, or error below 0.6 OCR confidence | Values read by vision from a poor scan |
| `IMAGE_QUALITY` | error | A page under the invoice is a poor or unreadable image (blurry, dark, faint, low resolution) |
| `DUPLICATE_INVOICE` | error | Same invoice number and supplier in another document |
| `CROSS_MISMATCH` | error | Same invoice elsewhere with different values |
| `CROSS_VERIFIED` | info | Matching invoice elsewhere agrees |
| `UNUSUAL_TAX_RATE`, `FUTURE_DATE`, `SUSPICIOUS_DATE`, `NEGATIVE_AMOUNT`, `ZERO_TOTAL`, `LOW_CONFIDENCE`, `LOW_OCR_QUALITY` | warning | Worth a look, not blocking |

**Needs review** means the invoice has at least one error and nobody has approved it. Approving keeps the issues visible but clears the flag.

## Accounts and tenant isolation

Every document belongs to one **workspace**; a user signs in and works in one workspace at a time. Signing up creates a personal workspace, so a solo user's documents are private to them; teams share a workspace, with roles (viewer, member, admin, owner).

```
browser ──cookie (HttpOnly)──▶ Next.js proxy ──X-API-Key + Bearer token──▶ FastAPI
                                                                             │ get_auth: token → session → user, workspace, role
                                                                             ▼
                                                          tenant session: SET LOCAL ROLE invoicelens_tenant
                                                                          app.workspace_id = <workspace>
```

- **Sessions.** Random 256-bit tokens; `auth_sessions` stores only their SHA-256. The web proxy keeps the token in an `HttpOnly` cookie and refuses state-changing requests whose `Origin` is another site.
- **First layer: every query filters by workspace.** `tenant()` gives each request a context (user, workspace, role) and a database session; endpoints look documents up with `owned()`, which answers 404 for anything outside the workspace.
- **Second layer: PostgreSQL row-level security.** Each transaction of a user request runs as the `invoicelens_tenant` role, with the workspace in `app.workspace_id` (`SET LOCAL`, so a pooled connection never carries it to the next request). Policies on documents, pages and invoices compare `workspace_id`; line items, issues and events are visible only when their parent is. That role has no access to users, workspaces, memberships or sessions. A query that forgot its workspace filter would still return only the caller's rows (`tests/test_isolation.py` checks this). Workers and maintenance run as the table owner, which RLS does not restrict, because they process every workspace.
- **Cross-document logic is per workspace.** Duplicate detection (by file hash and by invoice number), PDF↔PDF and PDF↔Excel cross-checks, keyword and semantic search only compare within the workspace. Semantic search uses pgvector's iterative HNSW scan, so filtering by workspace does not cut results short.
- **Files** are stored under `uploads/<workspace_id>/`.
- **Permissions.** Viewers read. Members upload, and correct or reprocess what they uploaded. Admins correct anything and manage members. Owners also manage owners. Corrections, approvals, uploads and reprocessing record the user.
- **Existing data.** Documents from before accounts have no workspace and are invisible; `python -m app.admin claim-orphans <email>` moves them into that user's workspace.

## Search

| Mode | How |
|---|---|
| `keyword` | Escaped `ILIKE` partial matching on invoice number, supplier, customer and line-item descriptions, plus Postgres full-text search (`websearch_to_tsquery`) on page text. |
| `semantic` | The query is embedded (`gemini-embedding-001`, 768-d, `RETRIEVAL_QUERY`) and compared by cosine distance to invoice summaries and page texts (HNSW index). Finds "office supplies" in a stationery invoice that never uses those words. |
| `hybrid` (default) | Reciprocal-rank fusion of both. Falls back to keyword with a warning if embeddings are unavailable. |

Results are collapsed to the best page per document, so one 300-page PDF cannot fill the list. Pages under 12 words and raw spreadsheet dumps are not embedded, because they add noise to semantic ranking.

## Scaling and production notes

- **Throughput** scales with worker count. Gemini calls dominate the time (about 5 s per digital invoice, 10–15 s per scan). Each worker runs up to 3 LLM calls in parallel for a large document.
- **Limits:**
  - 50 MB per file. Very large PDFs are streamed page by page, so memory stays flat.
  - The 3,600 s job timeout and 120 s per-call timeout keep a stuck call from holding a worker.
  - Vision is capped at 300 pages per document.
- **Not production-ready yet:**
  - A single shared API key, with no user accounts or roles.
  - Uploads are on a local volume (use object storage).
  - No virus scanning.
  - Schema changes use idempotent `ALTER … IF NOT EXISTS` at startup instead of Alembic migrations.
  - Gemini's free tier has daily quotas: the evaluation runs exhausted the embedding quota once, which is why the cooldown and backfill exist.
