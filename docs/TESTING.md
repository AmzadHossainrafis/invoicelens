# Testing

Six layers, from fast and isolated to slow and real. The first two run in CI on every push (see [CI](#ci)):

| Suite | What it covers | Gemini | Count | Last result |
|---|---|---|---|---|
| `backend/tests` (pytest) | Unit, API, accounts, tenant isolation and recovery tests | mocked | 335 | **335 passed** (2026-12-10) |
| `backend/scripts/api_smoke.py` | Every API endpoint, live on the running stack, with two accounts | not needed | 67 checks | **67/67** (2026-12-10) |
| `backend/scripts/e2e_check.py` | Live end-to-end on the running stack | real | 34 checks | **34/34** (2026-12-10) |
| `backend/scripts/edge_check.py` | Legacy `.xls`, upload bursts, race conditions | real | 7 checks | **7/7** |
| `frontend/e2e/ui_check.py` | Real Chromium driving the web UI (Playwright), signed in | real | 18 checks | **18/18** (2026-12-09) |
| Live fallback and alert test (2026-12-08) | Gemini failing, Claude answering or failing, alert emails | none (no key) | 4 cases | **passed**: see below |
| `backend/eval/invoice_check_eval.py` | The invoice check: real invoices let through, other documents stopped | real | 173 documents | see [EVALUATION.md](EVALUATION.md#invoice-check) |
| `backend/eval/run_eval.py` | Accuracy on 2 × 43 labelled documents | real | — | see [EVALUATION.md](EVALUATION.md) |

**Live fallback and alert test (2026-12-08).** There was no Anthropic key, so the real SDK was pointed (`ANTHROPIC_BASE_URL`) at a local stand-in for the Claude Messages API, and Grafana at Mailpit for email. With no Gemini key:
- Fallback answered: the invoice was extracted, validated and `completed`, Claude's tokens counted, and a **warning** email arrived.
- Fallback down (HTTP 500): 3 attempts (SDK retries included) per job run, RQ retried twice, the document `failed` showing only "Processing failed", and a **critical** email arrived (`fallback=failed`).
- No Anthropic key: a **critical** email with `fallback=off`.
- When the failures stopped, a **resolved** email arrived.

This test found one bug, now fixed: alert annotations were escaped (`$$labels`) as if Grafana expanded environment variables in them, and emails showed the raw template.

**Note on the last runs.** The final pytest run covers all code. The live suites last passed in full on 2026-12-06, before the last three reliability changes:
- the embedding-quota cooldown and backfill (the edge suite did run on it);
- fail-fast on a daily quota;
- disabling the SDK's built-in retries.

The evaluation runs then used up the Gemini free tier's daily quota: 500 generation requests and the embedding quota. The fail-fast path was verified live against that real exhausted quota. An upload failed in 4 s and showed only "Processing failed", with the cause in the worker log. Before the change it took 65 s and showed users the raw API error. **Re-run `e2e_check.py` and `ui_check.py` once the quota has reset.**

## How to run

```bash
# unit + API + recovery (needs the db and redis containers; uses a separate test database)
docker compose run --rm --no-deps api python -m pytest -q

# every API endpoint on the running stack; works without a Gemini key (about 2 min)
docker compose exec api python scripts/api_smoke.py

# The live scripts sign in as an account: by default each run signs up a throwaway one
# (script-<random>@example.test) and works in its new, empty workspace. Set E2E_EMAIL and
# E2E_PASSWORD to use one account (created on first use), e.g. so the browser test sees
# what e2e_check uploaded.
export E2E_EMAIL=uitest@example.test E2E_PASSWORD=some-long-password

# live end-to-end: generates its own sample files, uploads them, checks results
docker compose exec -e E2E_EMAIL -e E2E_PASSWORD api python scripts/e2e_check.py

# edge cases
docker compose exec api sh -c "pip install -q --user xlwt && python scripts/edge_check.py"

# browser test: right after e2e_check, with the same account (it corrects that data, so
# each run needs a fresh e2e_check run, i.e. a new E2E_EMAIL)
docker run --rm --network host -e E2E_EMAIL -e E2E_PASSWORD -v $PWD:/work -w /work \
  mcr.microsoft.com/playwright/python:v1.49.0-noble \
  sh -c "pip install -q playwright==1.49.0 && python frontend/e2e/ui_check.py backend/eval/dataset/batch_00.pdf data/ui_shots"
```

## What each suite checks

### pytest (335 tests, about 2 min)

| File | Tests | Focus |
|---|---|---|
| `test_extraction.py` | 18 | Magic-byte detection (a PDF renamed `.png`). Text layer versus OCR fallback. PNG/JPEG/TIFF OCR, including blurry low-quality JPEG. Multi-page TIFF. Multi-sheet XLSX. Semicolon/Latin-1 CSV. 5 kinds of corrupted file. Truncated PDF repaired and marked. Two-column header kept in reading order. |
| `test_ai_extraction.py` | 28 | Grounding catches invented values. Missing values stay null. Blank pages skip the LLM. Chunking and merging of invoices split across chunks. Page clamping. Number parsing (US/EU, parentheses, NaN). Spreadsheet mapping: synonyms, LLM fallback, a hallucinated column ignored. Vision routing (auto/always/off). Vision confidence caps. Very-poor-image reads flagged. Thread-safe client creation. Daily-quota fail-fast versus per-minute retry. |
| `test_validation.py` | 18 | Each rule, the absolute tolerance on large invoices, many rounded lines, review flag logic |
| `test_crosscheck.py` | 8 | Duplicates (each pair recorded once, also inside one file), mismatches with both values named, verified matches, small differences on large amounts, approvals that survive re-validation |
| `test_accounts.py` | 15 | Sign-up creates a personal workspace with the user as owner; email normalized; bad email, short password and a taken email refused. Sign-in and sign-out (a signed-out token stops working); a wrong email and a wrong password get the same answer. Passwords stored as argon2id, session tokens only as SHA-256; expired sessions refused. Data endpoints need a session as well as the API key. Sign-in rate limit. Roles: members edit only their own uploads, admins and owners everything, viewers nothing. History names who corrected. Membership rules (no owner made by an admin, the last owner can't leave). A removed member loses access at once. |
| `test_isolation.py` | 10 | Another workspace's document, file, page image, invoice, correction and reprocess all answer 404, and nothing changes. Lists, stats and bulk reprocess cover only the caller's workspace. Keyword, semantic and hybrid search never return another workspace's data. The same invoice or the same file in two workspaces is not a duplicate (and is, within one). Files stored per workspace. **Row-level security:** a tenant session with no workspace filter still sees only its own rows (ORM and raw SQL), can't read accounts, and can't write into another workspace. Documents from before accounts are invisible until claimed. |
| `test_api.py` | 48 | Auth, upload guardrails (unsupported, corrupted and blank files refused and deleted, poor photo accepted with a warning), upload limits and rejections, path-leak checks, list/filter/sort, corrections with history (NaN, Infinity and out-of-range amounts rejected with 422), approve/revoke, reprocess and reprocess-failed (refused while a run or a scheduled retry is pending), search modes, escaping of `%` and `_` |
| `test_invoice_check.py` | 35 | Only a confident, consistent "no" stops a document; an unclear or low-confidence answer doesn't. A scan must also fail on its page image, and no image is sent when vision is off. An invoice on page 150 of 200 is shown to the model. A stopped document costs no extraction, is told why, and stays out of review, retry and search. A failing check, a damaged file or the check switched off never loses a document. Reprocess checks again. Spreadsheets: no invoice data is stopped, an invoice laid out as a form is not, a ledger skips the check. |
| `test_filetypes.py` | 40 | Unsupported files refused by content whatever their name: programs, scripts, HTML/SVG/XML/RTF/email named `.csv` or `.png`, GIF/BMP/WebP/HEIC/AVIF images, videos, archives, Word/PowerPoint/OpenDocument/`.xlsb` in ZIPs, macro-enabled workbooks, `.doc`/`.ppt`/`.msg`/password-protected files in OLE containers. Advice by extension. A PDF named `.png` accepted with a warning. Every valid evaluation file still passes. |
| `test_guardrails.py` | 46 | Image-quality grades of the evaluation images (calibration anchors) and of 10 kinds of damaged copy. Integrity check: password, truncated, garbage and repairable PDFs; truncated PNG/JPEG; broken, renamed and CRC-damaged XLSX; binary and empty CSV. Blank pages skip OCR and Gemini. `IMAGE_QUALITY` reaches the invoice, sends it to review and survives a correction. |
| `test_metrics.py` | 22 | Endpoint hits counted by route pattern (ids never become labels), unknown paths share one label, `/metrics` and `/health` not counted, latency histogram. Worker counters written to Redis reach `/metrics`; processing a document counts it; refused uploads counted by reason. Only workers with a recent heartbeat count. Gemini input, output and thinking tokens are counted per call kind, from real SDK response objects, including for answers that are not valid JSON; embedding tokens come from the response total or the per-text counts; a missing count records nothing and raises nothing. The output parses; it is still served, with `dependency_up 0`, when Redis is down; counting never raises. |
| `test_recovery.py` | 10 | Crashed-worker documents re-queued. Live ones left alone. Give-up after 3 attempts. Lock heartbeat. Embedding-quota cooldown shared across processes. Backfill embeds skipped items and never embeds stubs or sheet dumps, and does nothing without a Gemini key. |
| `test_fallback.py` | 19 | Gemini's response schema converted to strict JSON Schema for Claude. Page images sent as image blocks. Gemini errors fail over to Claude with the same prompt and schema; a used-up quota fails over at once; each failure reason is counted, with `fallback` = `ok`, `failed` or `off`. No Gemini key goes straight to Claude. Without an Anthropic key nothing changes. When Claude fails too (unreachable, timeout, 500, 429, refusal, cut off, invalid JSON) the original Gemini error stands. Vision extraction fails over with its page images. Claude's tokens are counted. |
| `test_logging.py` | 13 | Setup is idempotent and quiets HTTP client libraries. Text and JSON formats, log file; an unwritable log file falls back to stdout. A shared log file rotates by copy and truncate while a process keeps writing to it. One line per request with route, status and duration; `/health` not logged; 5xx logged as errors. Request id generated, or the client's echoed only when safe. Document id carried into extraction threads. A full upload, processing and correction logs document ids, never file names, the API key, notes, values or query strings. |

### api_smoke.py (67 checks, about 2 min, no Gemini)

Every endpoint, plus the web app's proxy, against the real services:
- **Auth:** `/health` and `/metrics` need no key; everything else returns 401 without the key, with a wrong one, or with the key but no session.
- **Accounts:** two throwaway accounts are signed up. Sign-in with a wrong password fails, with the right one (email in capitals) works; `/auth/me` names the user, workspace and role; a new workspace is empty, with one owner.
- **Upload checks:** 6 bad files refused with their reasons (broken image, broken XLSX, `.docx`, HTML named `.pdf`, empty file, `.exe`). A repairable PDF is accepted with a warning. 5 valid files are queued, and the workers take each one to a final status.
- **Documents:** list with `limit` and `status`; detail with pages and events; download identical to the upload; page image as PNG; 404s.
- **Invoices:** the script inserts one invoice whose total is wrong. Validation flags it. Filters find it. PATCH rejects NaN, 1e15 and a malformed date with 422. Correcting the total clears the issue, changing it again flags it, and approving signs it off.
- **Search:** keyword search finds the invoice by a line item, and the default (hybrid) mode falls back to keyword without Gemini.
- **Other endpoints:** reprocess, reprocess-failed and stats all respond.
- **Isolation:** the second account gets 404 for the first one's document, file and invoice (read and PATCH), finds nothing by search, and its stats are zero.
- **Web proxy:** without a session it answers 401. Signing in through it sets an `HttpOnly` cookie and keeps the token out of the response; with the cookie it adds the key and the session; signing out ends it. A cross-site POST is refused (403). It doesn't expose `/metrics`.
- **Metrics:** `/metrics` counts the traffic by endpoint pattern, never by id.

Without a Gemini key, the uploaded documents end as "failed". This is expected, and the checks don't depend on extraction. Exit code 1 on any failure.

### e2e_check.py (34 checks, about 75 s)

- **Security and upload:** no key gives 401, unknown id gives 404, `.exe` refused, fake PDF refused, same file twice detected, empty file refused.
- **Extraction:** a digital PDF with 2 invoices and a blank page, field values. A scanned JPG through OCR. A planted wrong total is caught. A 2-page TIFF, CSV, and a 2-sheet XLSX ledger.
- **Cross-checks:** PDF↔Excel verified, PDF↔Excel mismatch, PDF↔PDF duplicate, scan↔Excel mismatch.
- **Failure:** truncated and password-protected PDFs are refused at upload, without leaking paths. Reprocess works, and reprocessing is idempotent.
- **Scale:** a 60-page PDF with 30 two-page invoices, all found with correct totals (28–47 s).
- **Search:** keyword by invoice number and by page text, semantic with words not in the document, hybrid.
- **Corrections:** fixing a total clears `TOTAL_MISMATCH` and `CROSS_MISMATCH`, re-verifies the ledger row and records history. Stats endpoint.

### edge_check.py (7 checks)

- Legacy `.xls` with Net/VAT/Gross headers mapped by Gemini.
- 20 simultaneous uploads accepted in 0.4 s and all processed (57 s with 2 workers).
- 15 distinct invoices not flagged as duplicates.
- Race: 5 copies uploaded at once each flag the other 4.
- No document processed twice.

### ui_check.py (18 checks, Chromium)

1. Signed out: the home page invites sign-up, and app pages send to sign-in.
2. Sign in through the form, back to the page asked for.
3. Home page explains the product and links to Documents.
4. Dashboard stats.
5. Upload with live status.
6. Status filter.
7. Document page.
8. Invoice filters kept in the URL.
9. Review screen with issues and the original page.
10. Live arithmetic check while typing.
11. Invalid correction error.
12. Approve with note, then revoke.
13. Related invoice opens the ledger with the row highlighted.
14. Correcting the ledger resolves the cross-check.
15. Keyword and semantic search.
16. Unknown invoice shows an error page.
17. Narrow (mobile) screen.
18. No JavaScript console errors.

## CI

`.github/workflows/ci-cd.yml` runs on every push and pull request:
1. Builds both images; the web build includes the TypeScript type check.
2. Validates the compose file, the Prometheus config and alert rules (`promtool`), and the Grafana dashboard JSON.
3. Runs pytest against real Postgres and Redis. `REQUIRE_DB=1` makes a missing database an error, not 200 skipped tests.
4. Starts the stack and runs `api_smoke.py`.

Pushes to `master` and `v*` tags then publish the images to Docker Hub (see the [README](../README.md#cicd-github-actions)). The suites that need Gemini (`e2e_check.py`, `edge_check.py`, `ui_check.py`, the evaluation) are not run in CI: each run would spend the Gemini free tier's daily quota.

## Bugs found by these tests

Each is covered by a test now.

| Found by | Bug |
|---|---|
| e2e | Error messages leaked the stored UUID file name and `/data/uploads` paths |
| e2e | Cross-check message showed the two values the wrong way round |
| e2e | Approving a duplicate invoice un-approved itself on re-validation |
| UI test | PDF preview blank in headless Chrome. Replaced with server-rendered page images. |
| UI test | Sticky action bar overlapped page content |
| Manual crash test (`docker compose kill worker`) | Document stuck in "processing" and Reprocess refused with 409. Fixed with locks, heartbeat and the recovery loop; recovery verified at 74 s. |
| Evaluation | Relative tolerance missed a 15.00 error on 57,697.00 |
| Evaluation | One 105 s LLM call with no timeout |
| Evaluation | Truncated PDF silently repaired |
| Evaluation | Wrong values from very poor photos not flagged |
| Evaluation | PDF two-column text glued together, giving a wrong invoice number |
| e2e after SDK upgrade | Duplicate Gemini clients created by parallel threads: one closed the connection pool under the others ("client has been closed") |
| Evaluation (quota exhausted) | An embedding outage added 60 s of backoff per document. Fixed with the shared cooldown and later backfill. |
| Live, quota exhausted | A daily quota went through 65 s of retries, and the SDK's hidden retries were stacked on ours. Now it fails in 4 s. |
| Review of user-facing errors | AI/API error details (quota, status codes, model names) reached users in the document error, its history and search messages. Users now see only "Processing failed" / "Semantic search failed"; details go to the server log. |
