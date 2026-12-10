# InvoiceLens API reference

The InvoiceLens REST API lets a client upload financial documents, follow their processing, read the extracted invoices, correct or approve them, and search. Every example response on this page was captured from the running system.

- **Base URL:** `http://localhost:8000`
- **Interactive docs (OpenAPI / Swagger):** <http://localhost:8000/docs>. The raw schema is at `/openapi.json`.
- **Format:** JSON, except uploads (`multipart/form-data`) and file and page downloads (binary).

## Contents

1. [Authentication](#authentication)
2. [Accounts and workspaces](#accounts-and-workspaces)
3. [Typical workflow](#typical-workflow)
4. [Document lifecycle](#document-lifecycle)
5. [Documents](#documents)
6. [Invoices](#invoices)
7. [Search](#search)
8. [Stats, health and metrics](#stats-health-and-metrics)
9. [Objects](#objects)
10. [Validation issue codes](#validation-issue-codes)
11. [Errors](#errors)
12. [Limits](#limits)

## Authentication

Two things identify a request:

```
X-API-Key: <API_KEY from .env>          every endpoint except GET /health and GET /metrics
Authorization: Bearer <session token>   every data endpoint: who is asking
```

A missing or wrong key returns `401 {"detail": "Invalid or missing API key"}`. A missing, unknown or expired session returns `401 {"detail": "Sign in first"}` (or `"Your session has expired: sign in again"`).

Get a token from `POST /auth/signup` or `POST /auth/login`. It lasts `SESSION_DAYS` (14 by default) or until `POST /auth/logout`.

```bash
KEY=change-me
B=http://localhost:8000
TOKEN=$(curl -s -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
     -d '{"email": "you@example.com", "password": "your password"}' $B/auth/login | jq -r .token)
H=(-H "X-API-Key: $KEY" -H "Authorization: Bearer $TOKEN")   # used by every example below
```

The web app never sends the key from the browser, and never shows the session token to page scripts. Its server-side proxy (`/api/*` on port 3000) adds the key, keeps the token in an `HttpOnly` cookie, and forwards only these paths: `documents`, `invoices`, `search`, `stats`, `health`, `auth` and `workspace`.

## Accounts and workspaces

Every document belongs to one **workspace**, and a request only ever sees the signed-in user's current workspace. Documents and invoices of other workspaces answer `404 Not found`, exactly as if they did not exist. Lists, stats, search, duplicate detection and cross-document checks never include them.

Signing up creates the account and a personal workspace, with the new user as its owner. Roles:

| Role | Can |
|---|---|
| `viewer` | Read everything in the workspace |
| `member` | + upload; correct, approve and reprocess **the documents they uploaded** |
| `admin` | + correct anything in the workspace; add, remove and change members (not owners) |
| `owner` | + make, change and remove owners. A workspace always keeps at least one owner. |

A change the role does not allow returns `403` with the reason. Document and invoice responses include `can_edit`, so a client can show or hide editing.

| Method and path | Body | Returns |
|---|---|---|
| `POST /auth/signup` | `{"email", "password" (10+ characters), "name"?}` | `201` `{token, user, workspace, role, workspaces}`; `409` if the email is taken; `422` for a bad email or short password |
| `POST /auth/login` | `{"email", "password"}` | `200`, same shape; `401 "Wrong email or password"` for either mistake; `429` after too many failed attempts |
| `POST /auth/logout` | — | `204`; the token stops working |
| `GET /auth/me` | — | `{user, workspace, role, workspaces: [{id, name, role}]}` |
| `POST /auth/workspace` | `{"workspace_id"}` | Switches this session to another workspace you belong to (`404` otherwise) |
| `PATCH /workspace` | `{"name"}` | Rename the current workspace (admins) |
| `GET /workspace/members` | — | `{members: [{id, email, name, role, joined_at}]}` |
| `POST /workspace/members` | `{"email", "role"}` | Add an existing account (admins). `404` if no account uses the email: they sign up first. |
| `PATCH /workspace/members/{user_id}` | `{"role"}` | Change a role (admins; owners for owner roles) |
| `DELETE /workspace/members/{user_id}` | — | Remove a member (admins), or leave (yourself). Their access ends at once. |

Processing history and invoice history entries made by a person carry `"by": "<name or email>"`.

## Typical workflow

```bash
# (sign in first: see Authentication, which sets $B and $H)

# 1. upload (returns at once; processing runs in the background)
curl "${H[@]}" -F "files=@invoice.pdf" -F "files=@ledger.xlsx" $B/documents

# 2. poll a document until status is completed, needs_review, not_invoice or failed
curl "${H[@]}" $B/documents/<document_id>

# 3. work through the review queue
curl "${H[@]}" "$B/invoices?needs_review=true"

# 4. correct a value, or approve as it is
curl "${H[@]}" -X PATCH -H "Content-Type: application/json" \
     -d '{"total": 350.00, "note": "checked with supplier"}' $B/invoices/<invoice_id>

# 5. search everything
curl "${H[@]}" "$B/search?q=office%20chairs"
```

## Document lifecycle

```
queued → processing → extracting_fields → completed
                                        → needs_review   (at least one invoice has an error-level issue)
                                        → failed         (see "error")
                  → not_invoice   (stopped by the invoice check)
```

| Status | Meaning |
|---|---|
| `queued` | Waiting for a worker |
| `processing` | Reading pages: text layer, OCR, spreadsheet tables |
| `extracting_fields` | AI extraction, validation and cross-checks |
| `completed` | Done; no invoice needs review |
| `needs_review` | Done; at least one invoice has an error and is not approved |
| `not_invoice` | Stopped before extraction: the document is clearly not an invoice or a receipt. `error` says what it looks like, e.g. `"Not an invoice. This looks like a purchase order: it orders goods or services but doesn't ask for payment."` Reprocess runs the check again. |
| `failed` | Could not be processed. The `error` field explains why. |

The `error` field on a failed document says one of two things:
- **A problem with the file**, which the user can act on. Most such files are refused at upload (see below); a file that only fails in the worker shows a reason such as `"No invoice or receipt found in this document"`.
- **Any other failure** (AI service, quota, internal): just `"Processing failed"`. The details are written to the server log only. Use **reprocess** to try again.

---

## Documents

### `POST /documents`: upload

Uploads one or more files. Responds `202 Accepted` immediately; processing runs in the background.

**Body:** `multipart/form-data` with one or more `files` fields.

**Accepted types:** `.pdf`, `.jpg`, `.jpeg`, `.png`, `.tif`, `.tiff`, `.xlsx`, `.xls`, `.csv`. The content must match the extension: a file is identified by its bytes, not its name.

```bash
curl "${H[@]}" -F "files=@ledger.csv" $B/documents
```

```json
{
  "documents": [
    {
      "id": "2b695ebb-bbae-4f9a-949c-66c21ca5901f",
      "filename": "ledger.csv",
      "file_type": "csv",
      "status": "queued",
      "error": null,
      "page_count": null,
      "attempts": 0,
      "processing_ms": null,
      "size_bytes": 198,
      "created_at": "2026-12-06T14:32:12.578249+00:00",
      "updated_at": "2026-12-06T14:32:12.578249+00:00",
      "duplicate_file_of": null,
      "warnings": []
    }
  ]
}
```

- `duplicate_file_of` is the id of an earlier document with byte-identical content, if any. The file is still processed, and the invoice-level duplicate check flags it.
- `warnings` lists problems that don't stop processing, e.g. `"Image is poor quality (blurry or out of focus): its invoices will need review"` or a PDF that had to be repaired.
- Unsupported files are refused with what they are and what to do instead, by extension (`".docx files (a Word document) aren't supported. Save or print it as PDF and upload the PDF."`) or by content, whatever the name (`"This file is a web page (HTML), which isn't supported. …"`, `"This file is an Excel workbook with macros, which isn't supported. …"`). A PDF named `.png` is accepted with a warning.
- Each file is opened and verified before it is stored (upload guardrails, see [ARCHITECTURE.md](ARCHITECTURE.md#upload-guardrails)). Refused: corrupted or truncated files (`"Corrupted PDF: the file can't be opened"`, `"Corrupted image: the file is incomplete or damaged"`), `"PDF is password-protected: …"`, `"Not an Excel workbook: …"`, `"Not a text CSV: …"`, and images that are blank or unreadable (`"The image can't be read: too blurry to read. Take a new photo or scan and upload it again"`).
- A file that is rejected does not fail the whole request. It appears in the list with an `error` and no `id`:

```json
{"documents": [{"filename": "a.exe", "error": ".exe files (a program) aren't supported. Programs and scripts are never accepted."}]}
```

Other rejections: `"File is empty"`, `"Unsupported or unrecognised file type: fake.pdf"`.

| Status | When |
|---|---|
| `202` | Accepted (check each entry for `error`) |
| `413` | A file is over `MAX_UPLOAD_MB` (default 50), or more than 100 files were sent in one request |
| `422` | No `files` field |

### `GET /documents`: list

| Query parameter | Type | Description |
|---|---|---|
| `status` | string | One of the [statuses](#document-lifecycle) |
| `file_type` | string | `pdf`, `image`, `xlsx`, `xls`, `csv` |
| `q` | string | Filename contains |
| `limit` | int | 1–200, default 50 |
| `offset` | int | Default 0 |

Newest first. Each entry is a [Document summary](#document-summary) plus `invoice_count`.

```json
{
  "total": 2,
  "documents": [
    {
      "id": "2b695ebb-bbae-4f9a-949c-66c21ca5901f",
      "filename": "ledger.csv",
      "file_type": "csv",
      "status": "completed",
      "error": null,
      "page_count": 1,
      "attempts": 1,
      "processing_ms": 5556,
      "size_bytes": 198,
      "created_at": "2026-12-06T14:32:12.578249+00:00",
      "updated_at": "2026-12-06T14:32:19.517396+00:00",
      "invoice_count": 1
    }
  ]
}
```

### `GET /documents/{id}`: status and results

Returns a [Document summary](#document-summary) plus:
- `pages`
- `invoices` (full [Invoice](#invoice) objects)
- `events` (the processing history)

| Query parameter | Type | Description |
|---|---|---|
| `include_text` | bool | Add each page's extracted `text` and spreadsheet `tables`. Default `false`. |

```json
{
  "id": "2b695ebb-bbae-4f9a-949c-66c21ca5901f",
  "filename": "ledger.csv",
  "file_type": "csv",
  "status": "completed",
  "error": null,
  "page_count": 1,
  "attempts": 1,
  "processing_ms": 5556,
  "size_bytes": 198,
  "created_at": "2026-12-06T14:32:12.578249+00:00",
  "updated_at": "2026-12-06T14:32:19.517396+00:00",
  "pages": [
    {"page_no": 1, "label": null, "method": "table", "ocr_confidence": null}
  ],
  "invoices": [
    {
      "id": "e302d4d3-f30b-4c3e-86ec-946e717ffb7d",
      "document_id": "2b695ebb-bbae-4f9a-949c-66c21ca5901f",
      "invoice_number": "INV-1042",
      "invoice_date": "2024-03-15",
      "supplier_name": "Acme Supplies Ltd",
      "customer_name": "Globex Corporation",
      "total": 345.0,
      "currency": "USD",
      "needs_review": false,
      "approved": false,
      "corrected": false,
      "page_start": 1,
      "page_end": 1,
      "subtotal": 300.0,
      "tax": 45.0,
      "confidence": {"invoice_number": 1.0, "invoice_date": 1.0, "supplier_name": 1.0,
                     "customer_name": 1.0, "subtotal": 1.0, "tax": 1.0, "total": 1.0, "currency": 1.0},
      "source": "spreadsheet",
      "line_items": [
        {"description": "Office chairs", "quantity": 2.0, "unit_price": 150.0, "amount": 300.0}
      ],
      "issues": []
    }
  ],
  "events": [
    {"event": "uploaded", "detail": null, "at": "2026-12-06T14:32:12.578249+00:00"},
    {"event": "status_change", "detail": {"status": "processing", "attempt": 1}, "at": "2026-12-06T14:32:13.944328+00:00"},
    {"event": "status_change", "detail": {"status": "extracting_fields", "pages": 1}, "at": "2026-12-06T14:32:14.400184+00:00"}
  ]
}
```

`404` if the document does not exist.

### `GET /documents/{id}/file`: original file

Returns the uploaded file with its original name (`Content-Disposition: inline`).

| Status | When |
|---|---|
| `404` | Unknown document |
| `410` | The stored file is gone |

### `GET /documents/{id}/pages/{page_no}/image`: page as PNG

Renders one page of a PDF or image document. This is the page shown next to the fields in the review screen. `page_no` starts at 1.

| Query parameter | Type | Description |
|---|---|---|
| `width` | int | 200–2400 px, default 1100 |

| Status | When |
|---|---|
| `200` | `image/png` |
| `400` | The document is a spreadsheet (no pages to render) |
| `404` | Unknown document or page |
| `410` | The stored file is gone |
| `422` | The page could not be rendered |

### `POST /documents/{id}/reprocess`: run one document again

Re-queues the document and replaces its previous results; invoices and issues are not duplicated. This works for failed and completed documents, and for documents stuck after a worker crash. Returns `202` with the [Document summary](#document-summary) (`status: "queued"`).

| Status | When |
|---|---|
| `409` | `"Document is already being processed"` |
| `404` | Unknown document |

Manual corrections to that document's invoices are lost, because extraction starts again from the file.

### `POST /documents/reprocess-failed`: run all failed documents again

Use this, for example, after an AI quota has reset. Returns `202`:

```json
{"requeued": ["3f9b9735-2a84-4366-bee7-f19470ff76a9"]}
```

---

## Invoices

### `GET /invoices`: filter the invoice list

| Query parameter | Type | Description |
|---|---|---|
| `q` | string | Invoice number, supplier or customer contains |
| `supplier` | string | Supplier contains (case-insensitive) |
| `customer` | string | Customer contains (case-insensitive) |
| `currency` | string | ISO code, e.g. `USD` |
| `needs_review` | bool | Review queue |
| `approved` | bool | Approved by a reviewer |
| `corrected` | bool | Manually corrected |
| `date_from`, `date_to` | date | `YYYY-MM-DD`, inclusive, on the invoice date |
| `min_total`, `max_total` | number | Inclusive |
| `issue_code` | string | Has this [issue](#validation-issue-codes), e.g. `TOTAL_MISMATCH`, `DUPLICATE_INVOICE` |
| `document_id` | string | Invoices from one document |
| `file_type` | string | Source document type |
| `sort` | string | `date`, `total`, `created`, `supplier`, `number`. Prefix `-` for descending. Default `-created`. |
| `limit` | int | 1–200, default 50 |
| `offset` | int | Default 0 |

Each entry is an [Invoice summary](#invoice-summary) plus `filename` and `issue_count`. `issue_count` counts errors and warnings, not info.

```bash
curl "${H[@]}" "$B/invoices?supplier=acme&limit=1"
```

```json
{
  "total": 1,
  "invoices": [
    {
      "id": "e302d4d3-f30b-4c3e-86ec-946e717ffb7d",
      "document_id": "2b695ebb-bbae-4f9a-949c-66c21ca5901f",
      "invoice_number": "INV-1042",
      "invoice_date": "2024-03-15",
      "supplier_name": "Acme Supplies Ltd",
      "customer_name": "Globex Corporation",
      "total": 345.0,
      "currency": "USD",
      "needs_review": false,
      "approved": false,
      "corrected": false,
      "filename": "ledger.csv",
      "issue_count": 0
    }
  ]
}
```

`422` for an unknown sort: `{"detail": "sort must be one of ['created', 'date', 'number', 'supplier', 'total']"}`.

### `GET /invoices/{id}`: one invoice

Returns the full [Invoice](#invoice) plus:
- `filename` and `file_type` of the source document;
- `history`: this invoice's corrections and approvals, oldest first.

```json
{
  "...": "all Invoice fields",
  "filename": "ledger.csv",
  "file_type": "csv",
  "history": [
    {
      "event": "correction",
      "detail": {
        "invoice_id": "ab2e354d-7d9b-4f34-92bd-7a91b390608f",
        "changes": {"total": [345.0, 350.0]},
        "note": "checked with supplier"
      },
      "at": "2026-12-06T14:33:46.949034+00:00"
    }
  ]
}
```

`404 {"detail": "Invoice not found"}` for an unknown id.

### `PATCH /invoices/{id}`: correct and/or approve

Only the fields you send change. Send `null` to clear a field.

| Field | Type | Notes |
|---|---|---|
| `invoice_number` | string | ≤ 128 characters |
| `invoice_date` | string | `YYYY-MM-DD` |
| `supplier_name`, `customer_name` | string | ≤ 512 characters |
| `subtotal`, `tax`, `total` | number | Rounded to 2 decimals |
| `currency` | string | 3-letter ISO code |
| `line_items` | array | **Replaces** all line items: `[{description, quantity, unit_price, amount}]`, up to 1000 |
| `approved` | bool | Reviewer sign-off. Issues stay visible, but `needs_review` becomes `false`. `false` revokes it. |
| `note` | string | ≤ 1000 characters, stored in the history |

After a change:
- The invoice is re-validated.
- Cross-checks run again against related invoices in other documents, so fixing one side of a mismatch clears it on both.
- Corrected fields get confidence 1.0.
- The document's status is updated.

The response is the updated [Invoice](#invoice) plus `changes` (`{field: [old, new]}`).

**Correct a value:**

```bash
curl "${H[@]}" -X PATCH -H "Content-Type: application/json" \
     -d '{"total": 350.00, "note": "checked with supplier"}' $B/invoices/<id>
```

```json
{
  "total": 350.0,
  "needs_review": true,
  "corrected": true,
  "changes": {"total": [345.0, 350.0]},
  "issues": [
    {
      "code": "TOTAL_MISMATCH",
      "field": "total",
      "severity": "error",
      "message": "Subtotal 300.00 + tax 45.00 = 345.00, but total is 350.00",
      "related_invoice_id": null
    }
  ],
  "...": "other Invoice fields"
}
```

**Approve despite the remaining issue:**

```bash
curl "${H[@]}" -X PATCH -H "Content-Type: application/json" \
     -d '{"approved": true, "note": "ok per email"}' $B/invoices/<id>
```

```json
{"needs_review": false, "approved": true, "changes": {}, "...": "other Invoice fields"}
```

| Status | When |
|---|---|
| `404` | Unknown invoice |
| `422` | `{"detail": "invoice_date must be YYYY-MM-DD"}`, `{"detail": "currency must be a 3-letter ISO code"}`, or an unknown field (`"Extra inputs are not permitted"`) |

---

## Search

### `GET /search`

| Query parameter | Type | Description |
|---|---|---|
| `q` | string | Required, 1–500 characters |
| `mode` | string | `keyword`, `semantic` or `hybrid` (default) |
| `limit` | int | 1–100, default 20 |

| Mode | Finds |
|---|---|
| `keyword` | Partial matches on invoice number, supplier, customer and line-item descriptions, plus full-text matches in page text (with `«highlighted»` snippets) |
| `semantic` | Results by meaning, using AI embeddings. "office furniture" finds an invoice for chairs. |
| `hybrid` | Both rankings merged (reciprocal rank fusion) |

Results are a mix of `invoice` hits and `page` hits. Only the best page per document is listed; `other_matching_pages` counts the rest.

```bash
curl "${H[@]}" "$B/search?q=office%20chairs&mode=keyword&limit=2"
```

```json
{
  "query": "office chairs",
  "mode": "keyword",
  "warning": null,
  "results": [
    {
      "type": "invoice",
      "document_id": "2b695ebb-bbae-4f9a-949c-66c21ca5901f",
      "filename": "ledger.csv",
      "page_no": 1,
      "score": 1.0,
      "invoice": {"id": "ab2e354d-7d9b-4f34-92bd-7a91b390608f", "invoice_number": "INV-1042",
                  "supplier_name": "Acme Supplies Ltd", "total": 345.0, "currency": "USD", "...": "Invoice summary"},
      "snippet": "INV-1042 · Acme Supplies Ltd → Globex Corporation · 345.00 USD"
    },
    {
      "type": "page",
      "document_id": "2b695ebb-bbae-4f9a-949c-66c21ca5901f",
      "filename": "ledger.csv",
      "page_no": 1,
      "label": null,
      "score": 0.0991,
      "snippet": "Acme Supplies Ltd|Globex Corporation|«Office» «chairs»",
      "other_matching_pages": 0
    }
  ]
}
```

**When the AI embedding service is unavailable:**
- `mode=semantic` returns `503 {"detail": "Semantic search failed"}`.
- `mode=hybrid` still returns keyword results, with `"warning": "Semantic search failed; showing keyword results only"`.

`score` is relative within one response: 1.0 for keyword invoice matches, cosine similarity for semantic, and the fused score for hybrid. Don't compare scores across modes.

---

## Stats, health and metrics

### `GET /stats`

```json
{
  "failed_you_can_retry": 1,
  "documents": 2,
  "documents_by_status": {"failed": 1, "completed": 1},
  "invoices": 1,
  "invoices_needing_review": 0,
  "issues_by_code": {"TOTAL_MISMATCH": 1},
  "avg_processing_ms": 6158
}
```

`failed_you_can_retry` counts the failed documents that `POST /documents/reprocess-failed` would re-run for the caller: all of them for an admin or owner, the member's own uploads for a member, none for a viewer.

### `GET /health`

No key needed. Returns `{"status": "ok"}`.

### `GET /metrics`

No key needed, so Prometheus can scrape it. Returns Prometheus text format: endpoint hit counts and latency, refused uploads, Gemini calls and tokens, documents processed, queue, workers and documents by status. It contains only counts and timings, never document content, file names or ids. It is not counted in the endpoint hit counts, and neither is `/health`. See [MONITORING.md](MONITORING.md).

```
invoicelens_http_requests_total{method="GET",route="/documents/{doc_id}",status="200"} 42.0
invoicelens_queue_jobs{state="queued"} 0.0
invoicelens_workers 2.0
```

---

## Objects

### Document summary

| Field | Type | Description |
|---|---|---|
| `id` | string (UUID) | |
| `filename` | string | Original file name |
| `file_type` | string | `pdf`, `image`, `xlsx`, `xls`, `csv` (detected from content) |
| `status` | string | See [lifecycle](#document-lifecycle) |
| `error` | string \| null | Why it failed, or why it is not an invoice (see [lifecycle](#document-lifecycle)) |
| `document_type` | string \| null | What the invoice check took it for. Invoices: `invoice`, `receipt`, `credit_note`, `proforma_invoice`. Others: `purchase_order`, `quotation`, `delivery_note`, `bank_statement`, `contract`, `letter`, `resume`, `identity_document`, `report`, `picture`, `spreadsheet`, `other`; or `unclear`. Null when it was not checked. |
| `page_count` | int \| null | Pages, or sheets for spreadsheets |
| `attempts` | int | Processing attempts, including retries and reprocessing |
| `processing_ms` | int \| null | Duration of the last successful run |
| `size_bytes` | int | |
| `created_at`, `updated_at` | ISO 8601 | UTC |

### Page

| Field | Type | Description |
|---|---|---|
| `page_no` | int | 1-based; the sheet index for spreadsheets |
| `label` | string \| null | Sheet name; `REPAIRED` for a damaged PDF that was repaired; `page error: …` if that page could not be read |
| `method` | string | `text` (PDF text layer), `ocr`, `table` (spreadsheet), `error` |
| `ocr_confidence` | number \| null | 0–1, for OCR pages; null for blank pages |
| `quality` | object \| null | For images and scanned pages: `grade` (`good`, `poor`, `unusable`, `blank`), `problems` (plain-language reasons) and `metrics` (OpenCV measurements) |
| `text`, `tables` | | Only with `include_text=true` |

### Invoice summary

`id`, `document_id`, `invoice_number`, `invoice_date` (`YYYY-MM-DD`), `supplier_name`, `customer_name`, `total`, `currency` (ISO 4217), `needs_review`, `approved`, `corrected`.

Any field can be `null`: the system never fills in a value the document does not contain.

### Invoice

All [Invoice summary](#invoice-summary) fields, plus:

| Field | Type | Description |
|---|---|---|
| `page_start`, `page_end` | int \| null | Pages the invoice occupies in its document |
| `subtotal`, `tax` | number \| null | |
| `confidence` | object | Per field, 0–1. Values that could not be found in the document text are capped at 0.3; values read from a page image are capped at 0.6; corrected fields are 1.0. |
| `source` | string | `llm` (from document text), `vision` (read from a poor scan's image), `spreadsheet` |
| `line_items` | array | `{description, quantity, unit_price, amount}` |
| `issues` | array of [Issue](#issue) | Errors first, then warnings, then info |

### Issue

| Field | Type | Description |
|---|---|---|
| `code` | string | See [codes](#validation-issue-codes) |
| `field` | string \| null | Affected field, e.g. `total` or `line_items[2]` |
| `severity` | string | `error` (puts the invoice in review), `warning`, `info` |
| `message` | string | Readable explanation, with the numbers involved |
| `related_invoice_id` | string \| null | The other invoice in a duplicate or cross-check |

### Event

`{event, detail, at}`.

| Event | Detail |
|---|---|
| `uploaded` | |
| `status_change` | `{status, ...}` |
| `correction` | `{invoice_id, changes, note}` |
| `approval` | `{invoice_id, approved, note}` |
| `reprocess_requested` | |
| `recovered_lost_job` | The worker died and the job was re-queued automatically |
| `file_repaired` | |
| `embedding_failed` | |
| `embeddings_backfilled` | |

---

## Validation issue codes

| Code | Severity | Meaning |
|---|---|---|
| `MISSING_FIELD` | error (number, date, supplier, total) / warning (others) | Field not in the document |
| `TOTAL_MISMATCH` | error | Subtotal + tax ≠ total |
| `LINE_ITEM_MISMATCH` | error | Quantity × unit price ≠ line amount |
| `LINE_ITEMS_SUBTOTAL_MISMATCH` | error | Sum of lines ≠ subtotal |
| `LINE_ITEMS_TOTAL_MISMATCH` | error | Sum of lines ≠ total (no subtotal) |
| `TAX_EXCEEDS_SUBTOTAL` | error | Tax larger than subtotal |
| `INVALID_DATE` | error | Date could not be read |
| `NOT_FOUND_IN_SOURCE` | error | Extracted value does not appear in the document: possibly invented |
| `SOURCE_FILE_DAMAGED` | error | The file was damaged and repaired; content may be incomplete |
| `READ_FROM_IMAGE` | info; error for very poor scans | Values read from the page image because OCR quality was low |
| `IMAGE_QUALITY` | error | A page under the invoice is a poor or unreadable image (blurry, dark, faint, low resolution) |
| `DUPLICATE_INVOICE` | error | Same invoice number and supplier in another document |
| `CROSS_MISMATCH` | error | The same invoice in another document has different values (both are named) |
| `CROSS_VERIFIED` | info | The same invoice in another document agrees |
| `UNUSUAL_TAX_RATE` | warning | Tax above 50% of the subtotal |
| `FUTURE_DATE` / `SUSPICIOUS_DATE` | warning | Date in the future, or before 2000 |
| `NEGATIVE_AMOUNT` | warning | Negative amount (may be a credit note) |
| `ZERO_TOTAL` | warning | Total is 0 |
| `LOW_CONFIDENCE` | warning | Extraction confidence below 0.7 |
| `LOW_OCR_QUALITY` | warning | Poor scan quality |

Amount checks allow 0.02 per added term for rounding.

## Errors

Errors use FastAPI's format:

```json
{"detail": "Invoice not found"}
```

Validation errors on the request itself list each problem:

```json
{"detail": [{"type": "extra_forbidden", "loc": ["body", "totl"], "msg": "Extra inputs are not permitted", "input": 1}]}
```

| Status | Meaning |
|---|---|
| `400` | Not possible for this document type |
| `401` | Missing or wrong API key |
| `404` | Document, invoice or page not found |
| `409` | Document is already being processed |
| `410` | The stored file is gone |
| `413` | File or request too large |
| `422` | Invalid parameter or body |
| `503` | Semantic search unavailable (AI service) |

Error messages never contain server file paths, stored file names or AI-service details.

## Limits

| Limit | Value |
|---|---|
| File size | 50 MB (`MAX_UPLOAD_MB`) |
| Files per upload request | 100 |
| List page size | 200 (`limit`) |
| Search results | 100 |
| Line items per correction | 1000 |
| Processing time per document | 1 hour (job timeout); each AI call 120 s |
| Automatic retries | AI calls up to 5 times with backoff; a failed job is retried twice, then marked `failed` |
