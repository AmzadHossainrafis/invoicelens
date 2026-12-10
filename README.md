# InvoiceLens

AI-powered document intelligence for invoices. Upload PDFs, scans, phone photos, TIFFs, Excel or CSV files. InvoiceLens extracts the invoice fields and line items with Google Gemini, checks every value with plain code, cross-checks documents against each other (PDF↔PDF, PDF↔Excel), and sends anything doubtful to a person for review. Everything is searchable by keyword and by meaning.

**[Documentation (PDF)](documentation/InvoiceLens-Documentation.pdf)** · [Architecture](docs/ARCHITECTURE.md) · [API reference](docs/API.md) · [Monitoring](docs/MONITORING.md) · [Evaluation](docs/EVALUATION.md) · [Tests](docs/TESTING.md) · [AI disclosure](docs/AI_DISCLOSURE.md) · [Walkthrough script](docs/WALKTHROUGH.md)

## What's new

### Documents that aren't invoices are stopped (10 December 2026)

Upload a CV, a contract or a purchase order by mistake, and InvoiceLens now tells you so, instead of trying to read an invoice out of it.

![The document list: a staff list, a quotation, a CV and a purchase order are each marked "Not an invoice" with the reason; the real invoice is completed](docs/images/screenshots/not-an-invoice.png)

- **What happens.** After the text is read, a quick AI check asks whether the document is an invoice. If it clearly isn't, processing stops, the document is marked **Not an invoice**, and the reason is shown. It stays out of the review queue and search results, and has its own filter.
- **What gets through.** Invoices, bills, receipts, credit notes and proforma invoices, not only in English, even behind a cover letter or deep inside a long file.
- **What is stopped.** Purchase orders, quotations, delivery notes, bank statements, contracts, letters, CVs, reports, pictures, and spreadsheets without invoice data.
- **When in doubt, it lets the document through.** The AI must be at least 90% sure, and for a scan it must also look at the page image before saying no. If the check itself fails, the document is processed as usual.
- **Tested with the real model:** none of 135 test invoices was stopped, and 37 of 38 other test documents were stopped every time they were tried ([details](docs/EVALUATION.md#invoice-check)).

There is no "process anyway" button; **Reprocess** runs the check again. Set `INVOICE_CHECK=false` to turn the check off, or change `INVOICE_CHECK_CONFIDENCE` to make it stricter or looser.

### Accounts and private workspaces (9 December 2026)

- **Sign up and sign in.** Each account gets its own workspace, and only its members can see what is uploaded there.
- **Work as a team.** Add people to a workspace as viewer, member, admin or owner. Members can correct only what they uploaded, and the history shows who made each correction.
- **A home page** explains the product. The document list has moved to `/documents`.

Upgrading from an older version? See [Quick start](#quick-start) to move your existing documents into your workspace.

## How it works

![How InvoiceLens works: upload, check the file, read the text, extract with AI, validate, review and search](docs/images/how-it-works.svg)

1. **Upload.** Drop files into the web app, or send them to the REST API. Many files can go at once.
2. **Check the file.** Before anything is stored, each file is opened and inspected. Wrong types (a Word file, a program, a web page), corrupted or password-protected files, and unreadable photos are refused straight away, with a message saying what to do. Poor but readable photos are accepted and marked for review.
3. **Read the text.** Accepted files wait in a queue, and background workers pick them up. A digital PDF's text is read directly. Scans and photos are cleaned up and read with OCR. Spreadsheets are read sheet by sheet. A quick AI check then stops documents that are clearly not invoices and says what they look like.
4. **Extract with AI.** Google Gemini turns the text into structured invoice data: number, date, supplier, customer, subtotal, tax, total, currency and line items. Anything it can't find stays empty rather than guessed, and every value must appear in the document.
5. **Validate.** Plain code checks the result: totals that don't add up, missing fields, duplicates, and the same invoice disagreeing between documents (PDF against PDF, PDF against Excel).
6. **Review and search.** Invoices that pass every check are *completed*. The rest are marked *needs review*: a person sees the original page next to the extracted fields, corrects what's wrong and approves it. Everything can be searched by keyword or by meaning.

Everything is stored in PostgreSQL, including the full history of corrections. Prometheus and Grafana track API traffic, VM usage and Gemini token use. The detailed design is in [ARCHITECTURE.md](docs/ARCHITECTURE.md).

## What it does

| Requirement | How |
|---|---|
| **Formats:** PDF, JPG, PNG, TIFF, XLSX, XLS, CSV | The type is detected from file content (magic bytes), not just the extension. Multi-page PDFs and TIFFs, and multi-sheet workbooks, are supported. Files up to 50 MB. |
| **Upload guardrails** | Unsupported files are refused with a fix to try, by name (`.heic`: export as JPEG; `.docx`: save as PDF; `.zip`: unpack it) and by content whatever the name: programs, scripts, web pages, Word/PowerPoint/OpenDocument files, archives, HEIC/WebP/GIF images, macro-enabled and password-protected workbooks. The browser refuses them before uploading. Every file is opened and verified before it is stored: corrupted, truncated, password-protected and look-alike files (a `.docx` renamed `.xlsx`, binary data named `.csv`) are refused with the reason, and cost no processing. OpenCV grades every image and scanned page for blur, darkness, faint writing and resolution: unreadable images are refused, poor ones are accepted with a warning and their invoices go to review (`IMAGE_QUALITY`), and blank pages are skipped. |
| **Invoice check** | Before any field is extracted, Gemini checks that the document is an invoice, bill, receipt, credit note or proforma. Anything clearly else is marked `not_invoice` with the reason. Uncertain documents are processed as usual. |
| **Text extraction and OCR** | The PDF text layer is used where it exists. Otherwise Tesseract OCR runs after OpenCV clean-up (upscale, denoise, deskew, adaptive threshold), page by page. Low-quality scans are also read by Gemini vision. |
| **AI field extraction** | Invoice number, date, supplier, customer, subtotal, tax, total, currency and line items. Gemini 2.5 Flash returns JSON against a fixed schema at temperature 0, with Claude as an optional fallback when Gemini fails. Missing values stay `null`, and every value must be found in the source text (grounding), so invented values are flagged. |
| **Validation** | Missing fields, invalid numbers and dates, subtotal + tax = total, quantity × price = amount, line items against the subtotal, tax rate sanity, duplicates, low confidence. Anything with an error sets **needs review**. |
| **Cross-verification** | Invoices are matched by normalised number across all documents: duplicates, mismatching amounts (with both values shown) and verified matches. |
| **REST API** | Upload (background processing), status, results, search, manual corrections and approval with history, reprocessing of one or all failed jobs, page images, stats. OpenAPI docs at `/docs`. |
| **Storage** | PostgreSQL with pgvector: metadata, extracted text per page, results, line items, validation issues, errors and a full processing and correction history. |
| **Search** | Keyword (full-text and partial match), semantic (Gemini embeddings and pgvector) and hybrid (rank fusion). |
| **Frontend** | Next.js and React. Drag-and-drop upload with live status, document and invoice lists with filters, a review screen with the original page next to the fields, live arithmetic checks while correcting, and search. |
| **Monitoring** | Prometheus and Grafana with a ready-made dashboard: hit count, rate, errors and latency for every API endpoint; VM CPU, memory, disk, network and load; CPU and memory per container; Gemini calls, failures and input/output/thinking tokens, queue, workers and documents by status. 11 alert rules, and email alerts from Grafana when Gemini fails. |
| **Accounts and workspaces** | Sign up and sign in. Each account gets a private workspace: only its members see its documents, invoices and search results, and duplicate and cross-document checks never look outside it. Teams share a workspace with roles (viewer, member, admin, owner); members correct only what they uploaded. Isolation is enforced twice: by every query, and by PostgreSQL row-level security. |
| **CI/CD** | GitHub Actions on every push: builds the images, runs the 335 tests and a live check of every API endpoint, then publishes the images to Docker Hub (`amzad880/invoicelens-api`, `amzad880/invoicelens-web`). |
| **Reliability** | Retries with backoff and timeouts on every AI call. A per-document lock, recovery of jobs lost to a worker crash, and corrupted or password-protected files refused at upload. An embedding-quota cooldown with later backfill. |

## Architecture and database schema

![Architecture: the browser talks to the Next.js web app, which proxies to the FastAPI API. The API stores files and data in PostgreSQL and queues jobs in Redis; two RQ workers extract invoices with Gemini (Claude as fallback); a maintenance loop recovers lost jobs; Prometheus and Grafana monitor everything and Grafana sends alert emails.](docs/images/architecture.png)

![Database schema: documents have pages, invoices and processing events; invoices have line items and validation issues, and a validation issue can point to a second invoice it was cross-checked against.](docs/images/database-schema.png)

Each service, every table column and the design decisions are explained in [ARCHITECTURE.md](docs/ARCHITECTURE.md). The images are rendered from its Mermaid diagrams: after changing one, run `docs/render_diagrams.py` (the command is at the top of the file).

## Processing pipelines: PDF, image, Excel and CSV

Every file goes through the same four stages. Only the first two depend on the file type:

1. **Check at upload.** The real type is detected from the file's first bytes, not its name. The file is opened and checked before anything is stored. Corrupted, password-protected and unreadable files are refused with the reason.
2. **Read** the file into pages (one per PDF page, image frame or spreadsheet sheet), check that it **is an invoice**, then **extract** the invoices. This is where the types differ, as described below.
3. **Normalise and check.** Numbers in any format (`1,234.56`, `1.234,56`), dates and currencies are normalised. Every value read from a page must appear in that page's text (grounding). Then the validation rules run: missing fields, subtotal + tax = total, quantity × price = amount, duplicates and low confidence.
4. **Cross-check and index.** The invoice is compared with every stored invoice by its number (PDF against PDF, PDF against Excel), and embedded for semantic search. Anything with an error goes to *needs review*.

The screenshots are from the review screen: the original on the left, the extracted fields and every check on the right.

### PDF

- **Digital PDFs.** PyMuPDF reads the text layer directly, with no OCR. Words are put back into reading order (rows top to bottom, columns kept apart), so a value from a right-hand column is not glued onto the line beside it.
- **Scanned pages.** A page with fewer than 40 characters of text is treated as a scan. It is rendered at 300 DPI and goes through the image pipeline below, so a PDF can mix text and scanned pages.
- **Extraction.** The text goes to Gemini 2.5 Flash in chunks of at most 10 pages or 30,000 characters. Gemini returns JSON against a fixed schema at temperature 0, and is told never to guess or calculate a value. One file can hold several invoices, each with its own page range. An invoice split across chunks is merged back together. Blank pages are skipped.
- **Large and damaged files.** Pages are read one at a time, so a 1,000-page PDF never sits in memory. A truncated PDF that MuPDF can repair is processed, but its invoices are flagged `SOURCE_FILE_DAMAGED`.

![A digital PDF invoice in the review screen: the PDF page next to its extracted fields and 6 line items, all checks passed, and a match with the same invoice in an Excel ledger](docs/images/screenshots/pipeline-pdf.png)

### Images (JPG, PNG, TIFF) and scanned pages

- **Quality grade.** OpenCV grades every image for blur, darkness, faint writing and resolution. An unreadable image is refused at upload. A poor one is accepted, but its invoices are flagged `IMAGE_QUALITY` for review. A blank page is skipped. A multi-page TIFF is read frame by frame.
- **Clean-up and OCR.** The image is converted to grey, enlarged to at least 1,600 px wide, denoised, straightened (deskew) and thresholded. Tesseract then reads it and reports how confident it is.
- **Gemini vision for weak OCR.** When OCR confidence is below 0.90 (`VISION_OCR_THRESHOLD`), the page image itself goes to Gemini vision, so photos with shadows, skew or blur are read from the picture rather than from garbled OCR text. Those invoices say "AI-read from image" and carry a `READ_FROM_IMAGE` note telling the reviewer to compare with the original.

![A phone photo of a receipt: OCR confidence was 89%, so Gemini read the image; the customer is missing and flagged, and the line items and totals add up](docs/images/screenshots/pipeline-image.png)

### Excel (XLSX and XLS)

- **Reading.** pandas reads every sheet, with openpyxl for `.xlsx` and xlrd for legacy `.xls`. Each sheet becomes one page. Empty rows and columns are dropped, and up to 50,000 rows are read per sheet. Macro-enabled and password-protected workbooks are refused at upload.
- **Column mapping.** The system first works out which column holds which field. Common headers (`Invoice No`, `Vendor`, `Net`, `VAT`, `Qty`, …) are matched by a list of synonyms. Only if that cannot find an invoice number and an amount does Gemini see the headers and 5 sample rows, and say which column is which, or that the sheet holds no invoices at all (like the ledger's README sheet).
- **Rows to invoices.** pandas reads every row. Rows sharing an invoice number become one invoice, and each row can be a line item. **Every value comes straight from a cell, so nothing can be invented.** Ledger invoices are then cross-checked against the PDFs and scans of the same invoices.

![An Excel ledger row in the review screen: the sheet with the row highlighted; its total does not add up, and it disagrees with the scanned PDF of the same invoice, so both errors are shown](docs/images/screenshots/pipeline-excel.png)

### CSV

- **Reading.** The delimiter (comma, semicolon, tab) is detected automatically, and the encoding is tried as UTF-8 (with or without BOM), Windows-1252, then Latin-1. Text that is not really a CSV (a web page or binary data named `.csv`) is refused at upload.
- **Same as Excel.** After reading, a CSV goes through exactly the same mapping and row grouping. The example below has German headers (`Rechnung`, `Datum`, `Lieferant`, `Kunde`, `Artikel`) and German numbers (`1.234,56`). The synonym list does not know these headers, so Gemini mapped the columns from the headers and sample rows. Two rows with the same invoice number became one invoice with two line items.

![A CSV export with German headers: two rows with the same invoice number grouped into one invoice with 2 line items, totals verified](docs/images/screenshots/pipeline-csv.png)

<details>
<summary><b>The whole pipeline as a diagram</b> (from <a href="docs/ARCHITECTURE.md#processing-pipeline">ARCHITECTURE.md</a>)</summary>

![Processing pipeline: upload checks, then page extraction by file type (PDF text layer, OCR for scans and images, tables for spreadsheets), AI extraction (text chunks, vision for low-confidence OCR, header mapping for tables), normalisation and grounding, validation, saving, cross-checks, embeddings, and the final status](docs/images/processing-pipeline.png)

</details>

## Quick start

Requirements: Docker with Compose, and a Gemini API key ([get one](https://aistudio.google.com/apikey)).

```bash
cp .env.example .env          # then set GEMINI_API_KEY (and change API_KEY)
docker compose up -d --build
```

- App: <http://localhost:3000>. **Create an account** (top right): you get a private workspace.
- API docs: <http://localhost:8000/docs> (send `X-API-Key: <API_KEY>` and a session token, see [API](#api))

**Upgrading an installation from before accounts existed?** Its documents belong to no workspace,
so nobody sees them. Sign up, then move them into your workspace once:
`docker compose exec api python -m app.admin claim-orphans you@example.com`.

- Monitoring: <http://localhost:3001> (Grafana, user `admin`, password `GRAFANA_ADMIN_PASSWORD`) and <http://localhost:9090> (Prometheus). See [MONITORING.md](docs/MONITORING.md).

To scale workers: `docker compose up -d --scale worker=4`. To reset all data: `docker compose down -v`.

Sample files: `backend/eval/dataset/` contains 43 generated documents covering every format, including broken ones. Regenerate with `docker compose run --rm api python eval/generate_dataset.py`.

## Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY` | — | Required (unless only the fallback model is used) |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Extraction model |
| `GEMINI_EMBED_MODEL` | `gemini-embedding-001` | Embeddings (768-d) |
| `GEMINI_TIMEOUT_S` | `120` | Per-call timeout |
| `GEMINI_THINKING_BUDGET` | `0` | Thinking tokens (0 = off; faster, no accuracy loss measured) |
| `VISION_MODE` | `auto` | `auto`: send pages with OCR confidence < `VISION_OCR_THRESHOLD` to Gemini vision; `always`; `off` |
| `VISION_OCR_THRESHOLD` | `0.90` | See above |
| `INVOICE_CHECK` | `true` | Stop documents that are clearly not invoices before extracting anything |
| `INVOICE_CHECK_CONFIDENCE` | `0.9` | How sure the AI must be (0 to 1) before a document is stopped. Higher stops fewer. |
| `MAX_UPLOAD_MB` | `50` | Upload limit per file |
| `API_KEY` | `change-me` | Shared key clients send as `X-API-Key`. The web app adds it server-side. |
| `SESSION_DAYS` | `14` | How long a sign-in lasts (set it for both `api` and `web`) |
| `LOGIN_ATTEMPTS_PER_15MIN` | `10` | Failed sign-ins per email address from one client IP; 5× that per IP, and 10× per email address from all IPs. Successful sign-ins are not counted. |
| `SIGNUPS_PER_HOUR_PER_IP` | `20` | Account creation limit per client IP |
| `TRUST_PROXY_HOPS` | `0` | Reverse proxies in front of `web` that append to `X-Forwarded-For`. With `0` the client address is the TCP peer and a client-sent `X-Forwarded-For` is ignored. Set `1` behind one proxy. |
| `ANTHROPIC_API_KEY` | — | Optional. Turns on the fallback model: requests Gemini cannot answer go to Claude. Invoice content is then also sent to Anthropic. |
| `FALLBACK_MODEL` | `claude-haiku-5-5` | Fallback model |
| `GEMINI_ATTEMPTS_BEFORE_FALLBACK` | `2` | Gemini tries before failing over (a used-up quota fails over at once) |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `LOG_FORMAT` | `text` | `text` for people, `json` (one object per line) for a log collector |
| `LOG_FILE` | `logs/<service>.log` | Set by `docker-compose.yml`. Log files are kept in `logs/`, rotated at 10 MB. See [MONITORING.md](docs/MONITORING.md#logs) |
| `GRAFANA_ADMIN_PASSWORD` | `admin` | Grafana login for user `admin` |
| `SMTP_ENABLED`, `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `ALERT_EMAIL` | off | Grafana alert emails when Gemini fails. See [MONITORING.md](docs/MONITORING.md#email-alerts). |
| `NODE_EXPORTER_ADDR` | `172.17.0.1` | Docker bridge address node-exporter listens on |
| `POSTGRES_*`, `DATABASE_URL`, `REDIS_URL`, `UPLOAD_DIR` | see `.env.example` | Infrastructure |

## API

All endpoints except `/health` and `/metrics` require `X-API-Key`. Every data endpoint also needs a signed-in user, `Authorization: Bearer <token>`, and only ever sees that user's current workspace: another workspace's documents and invoices answer `404`, as if they didn't exist. See the **[API reference](docs/API.md)** for parameters, real request/response examples, objects and error codes, or the interactive docs at `/docs`.

| Method and path | Purpose |
|---|---|
| `POST /auth/signup`, `POST /auth/login` | Create an account (with its personal workspace) or sign in. Returns a session token. |
| `POST /auth/logout`, `GET /auth/me` | End the session; who is signed in, the current workspace and role |
| `POST /auth/workspace` | Switch the session to another workspace you belong to |
| `GET /workspace/members`, `POST`, `PATCH /{user_id}`, `DELETE /{user_id}` | Members and roles of the current workspace (changes: admins) |
| `POST /documents` | Upload one or more files (`multipart`, field `files`). Returns `202` with document ids. Processing runs in the background. |
| `GET /documents` | List with status, type and filename filters |
| `GET /documents/{id}` | Status, pages, invoices, issues, history |
| `GET /documents/{id}/file` | Original file |
| `GET /documents/{id}/pages/{n}/image` | Page rendered as PNG |
| `POST /documents/{id}/reprocess` | Re-run one document (idempotent) |
| `POST /documents/reprocess-failed` | Re-run every failed document |
| `GET /invoices` | Filter by text, supplier, customer, currency, dates, totals, review/approved/corrected, issue code; sort; paginate |
| `GET /invoices/{id}` | Invoice with line items, issues and correction history |
| `PATCH /invoices/{id}` | Correct fields and line items, add a note, approve or revoke. Re-validates and re-runs cross-checks. |
| `GET /search?q=&mode=keyword\|semantic\|hybrid` | Search invoices and page text |
| `GET /stats`, `GET /health` | Dashboard counters, health |
| `GET /metrics` | Prometheus metrics (no API key; counts only) |

```bash
KEY=change-me
TOKEN=$(curl -s -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -d '{"email": "you@example.com", "password": "your password"}' localhost:8000/auth/login | jq -r .token)
H=(-H "X-API-Key: $KEY" -H "Authorization: Bearer $TOKEN")
curl "${H[@]}" -F "files=@invoice.pdf" -F "files=@ledger.xlsx" localhost:8000/documents
curl "${H[@]}" localhost:8000/documents/<id>
curl "${H[@]}" "localhost:8000/invoices?needs_review=true"
curl "${H[@]}" -X PATCH -H "Content-Type: application/json" \
     -d '{"total": 1452.00, "note": "checked with supplier"}' localhost:8000/invoices/<id>
curl "${H[@]}" "localhost:8000/search?q=office%20furniture&mode=hybrid"
```

Document status: `queued → processing → extracting_fields → completed | needs_review | failed`, or `not_invoice` straight after `processing` when the invoice check stops it.

## Tests and evaluation

```bash
docker compose run --rm --no-deps api python -m pytest -q          # unit + API + recovery tests
docker compose exec api python scripts/api_smoke.py                # every API endpoint, live (no Gemini needed)
docker compose exec api python scripts/e2e_check.py                # live end-to-end (real Gemini)
docker compose exec api sh -c "pip install -q --user xlwt && python scripts/edge_check.py"
# evaluation on a fresh database:
docker compose down -v && docker compose up -d
docker compose run --rm --no-deps -e E2E_API=http://api:8000 -v $PWD/backend/eval:/app/eval api python eval/run_eval.py
# then the LLM judge (Gemini) on that run:
docker compose run --rm --no-deps -v $PWD/backend/eval:/app/eval api python eval/llm_judge.py
```

To rebuild the documentation PDF after changing any Markdown file:

```bash
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/work" -w /work mcr.microsoft.com/playwright/python:v1.49.0-noble \
  sh -c "pip install -q --user markdown==3.7 playwright==1.49.0 && python docs/build_pdf.py"
```

See [docs/TESTING.md](docs/TESTING.md) for every suite, including the Playwright browser test, and [docs/EVALUATION.md](docs/EVALUATION.md) for the metrics.

### Evaluation: golden datasets, code rules and an LLM judge

**Golden datasets.** [`backend/eval/generate_dataset.py`](backend/eval/generate_dataset.py) builds a labelled set of 43 documents holding 53 invoices. Every document is rendered from structured data, and that data is saved as the answer key ([`labels.json`](backend/eval/dataset/labels.json)), so every expected value is exactly known. The set covers every input type the app accepts and the hard cases on purpose:

- text PDFs in 2 layouts, 4 currencies, US and EU number formats, and 5 date formats;
- receipts, files holding several invoices, and a 60-line invoice over 2 pages;
- scans, phone photos (2 heavily degraded), PNG screenshots and a 2-page TIFF;
- Excel ledgers, and a CSV with German headers and `1.234,56` numbers;
- non-invoices (a letter, a packing list) and 3 corrupted files;
- planted problems: missing fields, wrong totals, a duplicate, and invoices that disagree with the ledger.

Three sets were built from different seeds, so each has different suppliers, numbers and layouts:

| Set | Seed | Used for |
|---|---|---|
| Development | 20241205 | Finding and fixing problems |
| Held-out | 777 | Evaluated once, after all fixes; nothing was tuned on it |
| New | 20261208 | Fresh invoices for the LLM-judge evaluation (2026-12-08) |

**Scoring, two ways.**

1. **Code rules** ([`run_eval.py`](backend/eval/run_eval.py)) compare each extracted value with the answer key. Amounts must match to 0.01. Invoice numbers and names are compared after removing case, punctuation and words like "Ltd". Dates and currencies must be equal.
2. **LLM as a judge** ([`llm_judge.py`](backend/eval/llm_judge.py)). Gemini (`gemini-3.8-flash`, a different and newer model than the `gemini-2.5-flash` that does the extraction) grades every extracted invoice against its label. It never sees the rules' verdicts. It also judges what fixed rules cannot, such as line-item descriptions worded differently.

The judge is tested before it is trusted. It first grades 20 **control cases**: labels altered on purpose, where the right answer is known in advance. A total off by 1.00 or a changed digit must be "wrong"; "Ltd" for "Limited", the same day in another date format, or reworded item descriptions must be "correct".

**LLM-judge results** (new set, 2026-12-08):

| Check | Result |
|---|---|
| Judge on the control cases | **180 of 180 verdicts right** |
| Field accuracy: code rules / LLM judge | **96.2% / 96.2%** |
| Agreement between judge and rules on every field | **100%** (Cohen's kappa 1.00) |
| Agreement on line items | **100%** of 42 invoices (95.2% all right, by both) |

The two independent scorers reached the same verdict on every field of every invoice, so the scores below do not depend on how they are measured.

**Results on all three sets** (real Gemini API, full Docker stack):

| Metric | **New set** (2026-12-08) | **Held-out set** | Development set | Baseline (before fixes) |
|---|---|---|---|---|
| Field accuracy (8 fields × 53 invoices) | **96.2%** | **98.6%** | 98.8% | 94.3% |
| Invoices found: recall / precision | **98.1% / 100%** | **100% / 100%** | 100% / 100% | 96.2% / 100% |
| Line items all exactly right | **95.2%** | **93.0%** | 97.7% | 75.6% |
| Invented values | **1 of 11** | **0 of 10** | 0 of 9 | 1 of 8 |
| Valid documents processed | **39/40** | **40/40** | 40/40 | 40/40 |
| Planted problems caught | **29/29** | **29/29** | 29/29 | 26/29 |
| Invoices needing review that were flagged | **14/18** | **16/16** | 14/14 | — |
| False alarms | **0 of 34** | **2 of 37** | 0 of 39 | 1 |
| Seconds per document (median / p95) | **6.1 / 16.6** | **9.7 / 17.5** | 7.1 / 13.6 | 8.0 / 18.3 |
| Throughput, 2 workers | **12.5 docs/min** | **10.4 docs/min** | 14.4 docs/min | 9.1 docs/min |

**What the new set found.** Every planted problem was caught again, with no false alarms. But 4 of the 6 invoices with a wrong value were **not** sent to review, so "every wrong value is flagged" holds on the first two sets only:

- **OCR misspellings in names**, on two scans and a PNG: "Chittagong Stee**t**", "**G**yberdyne", "Holdings p**i**c". Grounding checks that a value appears in the text, and the misspelled name really is in the OCR text, so it passes.
- **One filled-in subtotal** (31.05) on a digital PDF that prints no subtotal: it is the correct sum of its single line, but it is not printed on the invoice, so it counts as invented.
- The 2 invoices that were flagged: a heavily degraded photo with 5 misread values, and a PNG with a misread line item, both caught by the arithmetic checks. The other degraded photo was refused as unreadable.

A second OCR engine for low-confidence pages (RapidOCR) would target the name misspellings. The new set ran on the development database rather than an empty one; its duplicate and cross-check results were all as expected. The Claude fallback model has not been evaluated. The full reports are in [docs/EVALUATION.md](docs/EVALUATION.md) and [backend/eval/results/](backend/eval/results/).

## CI/CD (GitHub Actions)

[`.github/workflows/ci-cd.yml`](.github/workflows/ci-cd.yml) runs on every push and pull request:

1. **test**: builds both images; validates the compose file, Prometheus config, alert rules and Grafana dashboard; runs the 335 pytest tests against real Postgres and Redis; starts the stack (API, workers, web) and checks every API endpoint live with `scripts/api_smoke.py`. No Gemini key is needed.
2. **publish**: only for pushes to `master` and `v*` tags, and only after **test** passes. Pushes `<user>/invoicelens-api` (API, worker and maintenance) and `<user>/invoicelens-web` to Docker Hub, tagged `latest` (master), `sha-<commit>`, and `1.2.3` / `1.2` for a `v1.2.3` tag.

To turn on publishing, add to the GitHub repository under Settings › Secrets and variables › Actions:

| Kind | Name | Value |
|---|---|---|
| Variable | `DOCKERHUB_USERNAME` | Your Docker Hub user or organisation |
| Secret | `DOCKERHUB_TOKEN` | A Docker Hub access token with Read & Write scope (Docker Hub › Account settings › Personal access tokens) |

Until `DOCKERHUB_USERNAME` is set, **publish** is skipped and only **test** runs.

## Project layout

```
backend/
  app/
    api/            REST endpoints (documents, invoices, search)
    extraction/     PDF text layer, OCR, spreadsheets, page rendering
    ai/             Gemini client, extraction prompts, grounding, normalisation, embeddings
    validation/     rules, cross-checks, re-validation
    tasks.py        processing pipeline (RQ job)
    worker.py       RQ worker entry point
    logging_setup.py  log format, request and document ids
    maintenance.py  lost-job recovery, embedding backfill
  tests/            pytest suites
  scripts/          live end-to-end and edge-case checks
  eval/             dataset generator, evaluation harness, results
frontend/           Next.js app (+ e2e/ui_check.py, Playwright)
monitoring/         Prometheus config and alerts, Grafana dashboard, container exporter
.github/workflows/   CI/CD: test, then publish images to Docker Hub
docs/               architecture, API, monitoring, evaluation, testing, AI disclosure, walkthrough
logs/               api.log, worker.log, maintenance.log (git-ignored)
LICENSE             Business Source License 1.1 (becomes Apache 2.0 on the Change Date)
documentation/      InvoiceLens-Documentation.pdf: all the docs in one file (rebuilt by docs/build_pdf.py)
```

## Security notes

- **Accounts and workspaces.** Every user signs in, and every document belongs to one workspace. Each account gets a personal workspace at sign-up: what you upload there, only you can see. A workspace can have more members, with roles: **viewers** read, **members** upload and correct what they uploaded, **admins** correct anything and manage members, **owners** also manage owners.
- **Isolation in two layers.** Every query filters by the caller's workspace, and PostgreSQL row-level security enforces it again: user requests run as a restricted database role that can only see the current workspace's rows, and can't read accounts at all. Duplicate checks, cross-document checks and search never look outside the workspace. Each workspace's files are stored in a folder of their own. Isolation is tested for every endpoint (`tests/test_isolation.py`).
- **Passwords and sessions.** Passwords are hashed with argon2id. A session is a random 256-bit token; the database stores only its SHA-256. The web app keeps it in an `HttpOnly`, `SameSite=Lax` cookie (`Secure` over HTTPS) that page scripts can't read, and refuses state-changing requests from other sites. Failed sign-ins are rate-limited per email and IP, per IP and per email, and a wrong email or password gets the same answer. The client IP comes from the TCP connection, or from the trusted proxies set with `TRUST_PROXY_HOPS`, never from a header the browser sends. Corrections and approvals record who made them.
- **The API key stays server-side.** The browser never sees it: the Next.js server adds it to each proxied call, and only allow-listed API paths are forwarded.
- All ports bind to `127.0.0.1`. Containers run as non-root users.
- Uploads are checked for allowed extension, matching content, size and emptiness. Stored files get random names. Error messages never include server paths.
- SQL goes through SQLAlchemy with bound parameters, and `LIKE` patterns are escaped.
- Secrets live in `.env`, which is git-ignored.

## Limitations

- **Very poor photos are the weak spot.** In evaluation, Gemini vision read some digits wrong on photos with OCR confidence below 0.4. These invoices are always sent to review, but the values need a human.
- **The evaluation data is synthetic.** It is varied and deliberately hard, but it is generated, not real supplier invoices. See [EVALUATION.md](docs/EVALUATION.md#limitations-of-this-evaluation).
- **Free-tier quotas.** Gemini's free tier allows about 500 generation requests per day; one full evaluation run uses several dozen, and the invoice check adds one small request per PDF or image. When the daily quota runs out, documents fail within seconds with "Processing failed" (the cause is in the worker log: `docker compose logs worker`), and **Reprocess failed** re-runs them after the reset. When the embedding quota runs out, semantic search pauses and documents are embedded automatically later, while extraction continues.
- **Not production-hardened yet.** Accounts have no email verification or password reset yet (they need email sending), members are added by email rather than invited, files are stored on a local volume rather than object storage, there is no virus scanning, and startup DDL is used instead of migrations.
- Handwritten invoices and languages other than English with non-Latin scripts were not evaluated.

## License

InvoiceLens is source-available under the [Business Source License 1.1](LICENSE), with the Apache License 2.0 as its Change License.

| You may | You may not |
|---|---|
| Clone, read and study the code | Run it in production (any live use for real work or customers, paid or free) |
| Fork, modify and build on it, and borrow its ideas and designs | Offer it, or something built from it, as a hosted service |
| Run it locally or in test, demo and evaluation environments | |
| Share copies, keeping the license with them | |

Each version becomes **Apache License 2.0** on its Change Date (2030-12-08), or four years after that version was first published, whichever comes first. From then on, production use is allowed too. For a production license before then, open an issue in the GitHub repository.

Ideas, algorithms and approaches are not covered by copyright, so learning from them is always allowed. The license covers the code and other files.
