# Walkthrough recording script (about 10 minutes)

A shot-by-shot plan for the demo video. Times are targets. **Say** lines are suggestions; put them in your own words.

## Before recording

```bash
docker compose down -v && docker compose up -d --build   # clean database
docker compose ps                                        # all services "running"
```

Prepare these files in one folder (all from `backend/eval/dataset/`):

| File | Shows |
|---|---|
| `batch_01.pdf` | 3 invoices in one PDF, with a blank page between them |
| `digital_05.pdf` | Planted total error (subtotal + tax ≠ total) |
| `photo_01.jpg` | Phone photo: OCR, then Gemini vision |
| `photo_05_poor.jpg` | Very poor photo: forced into review |
| `fax_batch.tiff` | 2-page TIFF |
| `ap_ledger_q1.xlsx` + `digital_07.pdf` + `scan_04.pdf` | Ledger rows that disagree with the PDF and the scan (`CROSS_MISMATCH`) |
| `scan_00.pdf` | Scan that agrees with its ledger row (`CROSS_VERIFIED`) |
| `digital_00.pdf` + `resubmitted_photo.jpg` | The same invoice submitted twice (duplicate) |
| `eu_lines.csv` | German headers and `1.234,56` numbers |
| `corrupt_not_an_image.jpg`, `corrupt_zip.xlsx`, `corrupt_truncated.pdf` | Failure handling (the truncated PDF is repairable, so it is processed but flagged `SOURCE_FILE_DAMAGED`) |

Open in browser tabs: `http://localhost:3000` (app) and `http://localhost:8000/docs` (API).

Semantic search needs the Gemini embedding quota. If the free-tier daily quota is used up, it returns "Semantic search failed" (keyword search still works). Try one semantic search before recording.

## 1 · Intro (0:00 – 0:45)

Show the README top and the architecture diagram in `docs/ARCHITECTURE.md`.

**Say:** "InvoiceLens takes invoices in any format (PDFs, scans, photos, Excel, CSV), extracts the key fields with Gemini, checks them with plain code, cross-checks documents against each other, and sends anything doubtful to a person. Everything runs with one `docker compose up`."

## 2 · Upload and live processing (0:45 – 2:30)

1. Documents page: drag in all the prepared files at once.
2. Point at the upload progress bar, then the status badges moving `queued → processing → extracting fields → completed / needs review` without reloading.
3. Point at the corrupt files: refused at upload with a readable reason, and the truncated PDF accepted with a warning and flagged as damaged. The two poor photos are accepted with an image-quality warning and their invoices carry `IMAGE_QUALITY`.

**Say:** "Upload returns immediately. Two background workers do the processing, so the API never blocks. A file is checked by its content, not just its extension: a file whose bytes don't match its name is refused. A broken file fails with a clear message and doesn't affect the others."

## 3 · Multi-invoice PDF and extraction (2:30 – 3:30)

Open `batch_01.pdf`.

1. Three invoices found, with page ranges. The blank page is skipped.
2. Open one invoice and show the page image next to the extracted fields and line items.

**Say:** "Digital PDFs use the real text layer. OCR runs only on pages that need it. Gemini returns structured JSON at temperature 0. Then every value is grounded: it must actually appear in the document text, otherwise it is flagged as a possible hallucination."

## 4 · Validation and review (3:30 – 5:30)

1. Invoices page: filter **Needs review**.
2. Open `digital_05.pdf`: the `TOTAL_MISMATCH` issue shows the exact arithmetic.
3. Correct the total. The live arithmetic check turns green while typing. Save with a note.
4. Show the history entry (old value → new value, note).
5. Open `photo_05_poor.jpg`: the `READ_FROM_IMAGE` error.

**Say:** "Validation is ordinary code, not AI: missing fields, arithmetic, line items against the subtotal, tax rate, dates. Very poor photos are read by Gemini vision, but no text exists to verify those values, so a person must check them. In the evaluation, these were exactly the cases where the model returned confident but wrong digits."

## 5 · Cross-verification (5:30 – 7:00)

1. Open `resubmitted_photo.jpg`: `DUPLICATE_INVOICE`, with a link to `digital_00.pdf`.
2. Open `digital_07.pdf`: `CROSS_MISMATCH` against `ap_ledger_q1.xlsx`. The message names the field and both values ("… here, … there").
3. Click the related invoice: the ledger opens with the row highlighted.
4. Show `scan_00.pdf`: `CROSS_VERIFIED` (the scan and the Excel row agree).

**Say:** "Every invoice is matched by normalised invoice number across all documents (PDF to PDF, PDF to Excel, scan to Excel), so duplicates and disagreements surface automatically."

## 6 · Search (7:00 – 8:00)

1. Search page, keyword: an invoice number, then a word from a line item.
2. Semantic: describe what you want instead of quoting it, e.g. "lighting and wiring" for the electrical supplier's LED panels and cables. Pick and test the query before recording.
3. Hybrid (default).

**Say:** "Keyword search uses Postgres full-text and partial matches. Semantic search uses Gemini embeddings in pgvector. Hybrid combines both rankings."

## 7 · API and reliability (8:00 – 9:00)

1. `localhost:8000/docs`: show the upload, status, results, search, `PATCH /invoices/{id}`, reprocess and reprocess-failed endpoints.
2. Documents page: **Reprocess failed**.
3. Optional, to show crash recovery: run `docker compose kill worker` during processing, then `docker compose up -d worker`. The maintenance loop re-queues the document within about a minute.

## 8 · Tests and evaluation (9:00 – 10:00)

Show `docs/EVALUATION.md` headline table and `docs/TESTING.md`.

**Say:** "There are unit and API tests, a live end-to-end suite, edge-case and browser tests, and an evaluation on 86 labelled synthetic documents in two sets: a development set and a held-out set generated with a different seed. The report shows where it fails as well as where it works: very poor photos are the weak spot, and they are flagged for review."

End on the limitations section of the README.
