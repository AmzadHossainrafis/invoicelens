# InvoiceLens

AI-powered document intelligence for invoices. Upload PDFs, scans, phone photos, TIFFs, Excel or CSV files. InvoiceLens extracts the invoice fields and line items with Google Gemini, checks every value with plain code, cross-checks documents against each other (PDF↔PDF, PDF↔Excel), and sends anything doubtful to a person for review. Everything is searchable by keyword and by meaning.

**[Documentation (PDF)](documentation/InvoiceLens-Documentation.pdf)** · [Architecture](docs/ARCHITECTURE.md) · [API reference](docs/API.md) · [Monitoring](docs/MONITORING.md) · [Evaluation](docs/EVALUATION.md) · [Tests](docs/TESTING.md) · [AI disclosure](docs/AI_DISCLOSURE.md) · [Walkthrough script](docs/WALKTHROUGH.md)

## How it works

![How InvoiceLens works: upload, check the file, read the text, extract with AI, validate, review and search](docs/images/how-it-works.svg)

1. **Upload.** Drop files into the web app, or send them to the REST API. Many files can go at once.
2. **Check the file.** Before anything is stored, each file is opened and inspected. Wrong types (a Word file, a program, a web page), corrupted or password-protected files, and unreadable photos are refused straight away, with a message saying what to do. Poor but readable photos are accepted and marked for review.
3. **Read the text.** Accepted files wait in a queue, and background workers pick them up. A digital PDF's text is read directly. Scans and photos are cleaned up and read with OCR. Spreadsheets are read sheet by sheet.
4. **Extract with AI.** Google Gemini turns the text into structured invoice data: number, date, supplier, customer, subtotal, tax, total, currency and line items. Anything it can't find stays empty rather than guessed, and every value must appear in the document.
5. **Validate.** Plain code checks the result: totals that don't add up, missing fields, duplicates, and the same invoice disagreeing between documents (PDF against PDF, PDF against Excel).
6. **Review and search.** Invoices that pass every check are *completed*. The rest are marked *needs review*: a person sees the original page next to the extracted fields, corrects what's wrong and approves it. Everything can be searched by keyword or by meaning.

Everything is stored in PostgreSQL, including the full history of corrections. Prometheus and Grafana track API traffic, VM usage and Gemini token use. The detailed design is in [ARCHITECTURE.md](docs/ARCHITECTURE.md).

## What it does

| Requirement | How |
|---|---|
| **Formats:** PDF, JPG, PNG, TIFF, XLSX, XLS, CSV | The type is detected from file content (magic bytes), not just the extension. Multi-page PDFs and TIFFs, and multi-sheet workbooks, are supported. Files up to 50 MB. |
| **Upload guardrails** | Unsupported files are refused with a fix to try, by name (`.heic`: export as JPEG; `.docx`: save as PDF; `.zip`: unpack it) and by content whatever the name: programs, scripts, web pages, Word/PowerPoint/OpenDocument files, archives, HEIC/WebP/GIF images, macro-enabled and password-protected workbooks. The browser refuses them before uploading. Every file is opened and verified before it is stored: corrupted, truncated, password-protected and look-alike files (a `.docx` renamed `.xlsx`, binary data named `.csv`) are refused with the reason, and cost no processing. OpenCV grades every image and scanned page for blur, darkness, faint writing and resolution: unreadable images are refused, poor ones are accepted with a warning and their invoices go to review (`IMAGE_QUALITY`), and blank pages are skipped. |
| **Text extraction and OCR** | The PDF text layer is used where it exists. Otherwise Tesseract OCR runs after OpenCV clean-up (upscale, denoise, deskew, adaptive threshold), page by page. Low-quality scans are also read by Gemini vision. |
| **AI field extraction** | Invoice number, date, supplier, customer, subtotal, tax, total, currency and line items. Gemini 2.5 Flash returns JSON against a fixed schema at temperature 0. Missing values stay `null`, and every value must be found in the source text (grounding), so invented values are flagged. |
| **Validation** | Missing fields, invalid numbers and dates, subtotal + tax = total, quantity × price = amount, line items against the subtotal, tax rate sanity, duplicates, low confidence. Anything with an error sets **needs review**. |
| **Cross-verification** | Invoices are matched by normalised number across all documents: duplicates, mismatching amounts (with both values shown) and verified matches. |
| **REST API** | Upload (background processing), status, results, search, manual corrections and approval with history, reprocessing of one or all failed jobs, page images, stats. OpenAPI docs at `/docs`. |
| **Storage** | PostgreSQL with pgvector: metadata, extracted text per page, results, line items, validation issues, errors and a full processing and correction history. |
| **Search** | Keyword (full-text and partial match), semantic (Gemini embeddings and pgvector) and hybrid (rank fusion). |
| **Frontend** | Next.js and React. Drag-and-drop upload with live status, document and invoice lists with filters, a review screen with the original page next to the fields, live arithmetic checks while correcting, and search. |
| **Monitoring** | Prometheus and Grafana with a ready-made dashboard: hit count, rate, errors and latency for every API endpoint; VM CPU, memory, disk, network and load; CPU and memory per container; Gemini calls and input/output/thinking tokens, queue, workers and documents by status. 9 alert rules. |
| **CI/CD** | GitHub Actions on every push: builds the images, runs the 237 tests and a live check of every API endpoint, then publishes the images to Docker Hub (`amzad880/invoicelens-api`, `amzad880/invoicelens-web`). |
| **Reliability** | Retries with backoff and timeouts on every AI call. A per-document lock, recovery of jobs lost to a worker crash, and corrupted or password-protected files refused at upload. An embedding-quota cooldown with later backfill. |

## Quick start

Requirements: Docker with Compose, and a Gemini API key ([get one](https://aistudio.google.com/apikey)).

```bash
cp .env.example .env          # then set GEMINI_API_KEY (and change API_KEY)
docker compose up -d --build
```

- App: <http://localhost:3000>
- API docs: <http://localhost:8000/docs> (send `X-API-Key: <API_KEY>`)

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
| `MAX_UPLOAD_MB` | `50` | Upload limit per file |
| `API_KEY` | `change-me` | Shared key clients send as `X-API-Key`. The web app adds it server-side. |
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

All endpoints except `/health` require `X-API-Key`. See the **[API reference](docs/API.md)** for parameters, real request/response examples, objects and error codes, or the interactive docs at `/docs`.

| Method and path | Purpose |
|---|---|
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
curl -H "X-API-Key: $KEY" -F "files=@invoice.pdf" -F "files=@ledger.xlsx" localhost:8000/documents
curl -H "X-API-Key: $KEY" localhost:8000/documents/<id>
curl -H "X-API-Key: $KEY" "localhost:8000/invoices?needs_review=true"
curl -H "X-API-Key: $KEY" -X PATCH -H "Content-Type: application/json" \
     -d '{"total": 1452.00, "note": "checked with supplier"}' localhost:8000/invoices/<id>
curl -H "X-API-Key: $KEY" "localhost:8000/search?q=office%20furniture&mode=hybrid"
```

Document status: `queued → processing → extracting_fields → completed | needs_review | failed`.

## Tests and evaluation

```bash
docker compose run --rm --no-deps api python -m pytest -q          # unit + API + recovery tests
docker compose exec api python scripts/api_smoke.py                # every API endpoint, live (no Gemini needed)
docker compose exec api python scripts/e2e_check.py                # live end-to-end (real Gemini)
docker compose exec api sh -c "pip install -q --user xlwt && python scripts/edge_check.py"
# evaluation on a fresh database:
docker compose down -v && docker compose up -d
docker compose run --rm --no-deps -e E2E_API=http://api:8000 -v $PWD/backend/eval:/app/eval api python eval/run_eval.py
```

To rebuild the documentation PDF after changing any Markdown file:

```bash
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/work" -w /work mcr.microsoft.com/playwright/python:v1.49.0-noble \
  sh -c "pip install -q --user markdown==3.7 playwright==1.49.0 && python docs/build_pdf.py"
```

See [docs/TESTING.md](docs/TESTING.md) for every suite, including the Playwright browser test, and [docs/EVALUATION.md](docs/EVALUATION.md) for the metrics.

### Evaluation: golden dataset and scores

**Golden dataset.** [`backend/eval/generate_dataset.py`](backend/eval/generate_dataset.py) builds a labelled set of 43 documents holding 53 invoices. Every document is rendered from structured data, and that data is saved as the answer key ([`labels.json`](backend/eval/dataset/labels.json)), so every expected value is exactly known. The set covers every input type the app accepts and the hard cases on purpose:

- text PDFs in 2 layouts, 4 currencies, US and EU number formats, and 5 date formats;
- receipts, files holding several invoices, and a 60-line invoice over 2 pages;
- scans, phone photos (2 heavily degraded), PNG screenshots and a 2-page TIFF;
- Excel ledgers, and a CSV with German headers and `1.234,56` numbers;
- non-invoices (a letter, a packing list) and 3 corrupted files;
- planted problems: missing fields, wrong totals, a duplicate, and invoices that disagree with the ledger.

A **held-out set** is built the same way from a different seed (different suppliers, numbers and layouts). It was evaluated once, after all changes, and nothing was tuned on it.

**Scoring.** [`backend/eval/run_eval.py`](backend/eval/run_eval.py) uploads every file to the running system and compares each extracted value with the answer key, using fixed rules in code:

- amounts must match to 0.01;
- invoice numbers and names are compared after removing case, punctuation and words like "Ltd";
- dates and currencies must be equal.

No LLM is used as a judge. Every expected value is exact, so a fixed rule gives the same verdict on every run and cannot be talked into accepting a wrong amount.

**Results** (real Gemini API, full Docker stack, fresh database; last run 2026-12-06):

| Metric | **Held-out set** | Development set | Baseline (before fixes) |
|---|---|---|---|
| Field accuracy (8 fields × 53 invoices) | **98.6%** | 98.8% | 94.3% |
| Invoices found: recall / precision | **100% / 100%** | 100% / 100% | 96.2% / 100% |
| Line items all exactly right | **93.0%** | 97.7% | 75.6% |
| Invented values | **0 of 10** | 0 of 9 | 1 of 8 |
| Planted problems caught | **29/29** | 29/29 | 26/29 |
| Invoices needing review that were flagged | **16/16** | 14/14 | — |
| False alarms | **2 of 37** | 0 of 39 | 1 |
| Seconds per document (median / p95) | **9.7 / 17.5** | 7.1 / 13.6 | 8.0 / 18.3 |
| Throughput, 2 workers | **10.4 docs/min** | 14.4 docs/min | 9.1 docs/min |

Every wrong value was flagged for review, and none was invented. All remaining errors are on deliberately degraded photos. The Claude fallback model has not been evaluated. The full report, with the error analysis and what each fix changed, is in [docs/EVALUATION.md](docs/EVALUATION.md).

## CI/CD (GitHub Actions)

[`.github/workflows/ci-cd.yml`](.github/workflows/ci-cd.yml) runs on every push and pull request:

1. **test**: builds both images; validates the compose file, Prometheus config, alert rules and Grafana dashboard; runs the 237 pytest tests against real Postgres and Redis; starts the stack (API, workers, web) and checks every API endpoint live with `scripts/api_smoke.py`. No Gemini key is needed.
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

- **There is no user login.** A single shared API key protects the API. The browser never sees it: the Next.js server adds it to each proxied call, and only allow-listed API paths are forwarded.
- All ports bind to `127.0.0.1`. Containers run as non-root users.
- Uploads are checked for allowed extension, matching content, size and emptiness. Stored files get random names. Error messages never include server paths.
- SQL goes through SQLAlchemy with bound parameters, and `LIKE` patterns are escaped.
- Secrets live in `.env`, which is git-ignored.

## Limitations

- **Very poor photos are the weak spot.** In evaluation, Gemini vision read some digits wrong on photos with OCR confidence below 0.4. These invoices are always sent to review, but the values need a human.
- **The evaluation data is synthetic.** It is varied and deliberately hard, but it is generated, not real supplier invoices. See [EVALUATION.md](docs/EVALUATION.md#limitations-of-this-evaluation).
- **Free-tier quotas.** Gemini's free tier allows about 500 generation requests per day; one full evaluation run uses several dozen. When the daily quota runs out, documents fail within seconds with "Processing failed" (the cause is in the worker log: `docker compose logs worker`), and **Reprocess failed** re-runs them after the reset. When the embedding quota runs out, semantic search pauses and documents are embedded automatically later, while extraction continues.
- **Not production-hardened.** There are no user accounts or roles, files are stored on a local volume rather than object storage, there is no virus scanning, and startup DDL is used instead of migrations.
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
