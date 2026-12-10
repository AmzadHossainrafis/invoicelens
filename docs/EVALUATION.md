# InvoiceLens evaluation

All numbers below come from real runs of the full system: Docker stack, real Gemini API, two workers, fresh database for each run. Raw outputs are in [`backend/eval/results/`](../backend/eval/results/). Each run writes `report.md` (readable) and `results.json` (every per-document and per-field outcome).

## Headline

Final system, on two labelled sets of 43 documents / 53 invoices each:

| Metric | Development set | **Held-out set** | Baseline (dev set, before fixes) |
|---|---|---|---|
| Field accuracy (8 fields × 53 invoices) | 98.8% | **98.6%** | 94.3% |
| Invoice detection recall / precision | 100% / 100% | **100% / 100%** | 96.2% / 100% |
| Line items all exactly right (per invoice) | 97.7% | **93.0%** | 75.6% |
| Hallucinated values (value returned where the document has none) | 0 of 9 | **0 of 10** | 1 of 8 |
| Valid documents processed successfully | 40/40 | **40/40** | 40/40 |
| Planted problems caught (duplicates, arithmetic, missing field, cross-document mismatches) | 29/29 | **29/29** | 26/29 |
| Invoices that should be reviewed and were flagged | 14/14 | **16/16** | n/a¹ |
| False alarms (flagged, nothing wrong) | 0 of 39 | **2 of 37** | 1 |
| Median / p95 seconds per document | 7.1 / 13.6² | **9.7 / 17.5** | 8.0 / 18.3 (max 105.5) |
| Throughput, 2 workers | 14.4 docs/min² | **10.4 docs/min** | 9.1 docs/min |

¹ The baseline used an earlier, stricter definition. 4 clean invoices were flagged; 3 of those flags were real extraction errors caught by validation and 1 was a true false alarm.
² The embedding API quota was exhausted during the final development run, so it skipped embeddings, which take about 1–2 s per document. The held-out timing includes embeddings and is the representative figure.

**What matters most for an accounts-payable tool:**
- Every invoice with a wrong extracted value was sent to review, on both sets. Wrong values were never stored as "completed".
- No value was invented on either set.
- The remaining errors are all on deliberately poor photos and one PNG. All of them were flagged.

A third set, evaluated on 2026-12-08 with an LLM judge, showed that the first two points do not always hold: see the next section.

## New golden set and LLM as a judge (2026-12-08)

A third set was generated from a new seed (`generate_dataset.py eval/newset 20261208`): the same recipe as above, with 43 documents and 53 invoices, none of whose invoice numbers appear in the other sets. It was run through the current system, then scored twice:

1. by the **code rules** in `run_eval.py` (described below under "How a field is scored");
2. by an **LLM judge**, [`backend/eval/llm_judge.py`](../backend/eval/llm_judge.py).

### How the judge works

- **Model.** `gemini-3.8-flash` (`JUDGE_MODEL`). It is a newer model than the `gemini-2.5-flash` that extracted the values, so no model grades its own answers. (`gemini-2.5-pro` was the first choice; Google no longer offers it to new API users.)
- **Input.** For each invoice the system found, the judge gets the label and the extraction as JSON. It never sees the rules' verdicts.
- **Output.** A verdict for each of the 8 fields (`correct`, `correct_null`, `wrong`, `missed`, `hallucinated`), with a one-sentence reason for anything not correct. For line items it gives `all_correct` or `some_wrong`, matching items by quantity, price and amount, with descriptions allowed to be worded differently.
- **Settings.** Temperature 0, with a JSON schema for the answer.

**The judge is tested first.** 20 control cases are labels altered on purpose, where the right verdict is known:

| Alteration | Must be judged |
|---|---|
| Last digit of the invoice number changed | wrong |
| Total + 1.00 | wrong |
| Customer removed, or a customer added where there is none | missed / hallucinated |
| One line amount + 10 | some_wrong |
| Date written another way (`5 December 2024`) | correct |
| Supplier written another way (`Ltd` → `Limited`, upper case) | correct |
| Tax off by 0.004 | correct |
| Item descriptions reworded and items shuffled | all_correct |

### Results

| Check | Result |
|---|---|
| Judge on the control cases | **180 of 180 verdicts right** |
| Field accuracy: code rules / LLM judge | **96.2% / 96.2%** |
| Agreement on every field (right or not) | **100%**, Cohen's kappa 1.00 |
| Exact verdict agreement (all 5 classes) | 100% on every field |
| Line items all right: rules / judge | 95.2% / 95.2% (agreement 100% of 42 invoices) |
| Judge cost | 75,514 input, 11,362 output and 33,427 thinking tokens for 72 calls |

The judge and the rules agree on every field of every invoice, and the judge passes every control case. So the rule-based scores in this report are not an artefact of how values are compared. Full output: [`backend/eval/results/newset/`](../backend/eval/results/newset/) (`report.md`, `judge_report.md`, `judge.json`).

### What the system scored on the new set

| Metric | New set | Held-out set |
|---|---|---|
| Field accuracy | 96.2% | 98.6% |
| Invoices found: recall / precision | 98.1% / 100% | 100% / 100% |
| Line items all exactly right | 95.2% | 93.0% |
| Invented values | 1 of 11 | 0 of 10 |
| Planted problems caught | 29/29 | 29/29 |
| Invoices needing review that were flagged | **14/18** | 16/16 |
| False alarms | 0 of 34 | 2 of 37 |
| Median / p95 seconds per document | 6.1 / 16.6 | 9.7 / 17.5 |

Field accuracy by type: 100% on CSV, Excel, receipts, multi-invoice, multi-page, TIFF and ordinary photos; 99.0% on text PDFs; 95.8% on scans and PNGs; 25% on the 2 heavily degraded photos.

**Errors, and which were flagged.** 6 invoices had a wrong value; 2 were flagged for review and 4 were not:

| File | Error | Flagged? | Why |
|---|---|---|---|
| `photo_05_poor.jpg` | 5 values misread (e.g. total 22,596.25 for 22,584.25) | yes | arithmetic and image-quality checks |
| `image_00.png` | one line item misread | yes | line items do not add up |
| `scan_01.pdf` | supplier "Chittagong Stee**t** Fabricators" | **no** | the OCR text has the same misspelling, so grounding finds it |
| `scan_05.pdf` | customer "**G**yberdyne Systems" | **no** | same: an OCR misspelling |
| `image_01.png` | customer "Acme Holdings p**i**c" | **no** | same: an OCR misspelling |
| `digital_04.pdf` | subtotal 31.05 filled in: the invoice prints no subtotal or tax, only one line of 31.05 and a total of 31.05 | **no** | 31.05 is in the text and adds up, so no check objects; it is counted as invented because the invoice does not print it |

The heavily degraded `photo_04_poor.jpg` was refused at upload as unreadable, so its invoice was not found.

**What this changes.** On the first two sets every wrong value was flagged; on this set 4 were not. Three are names misspelled by OCR, which grounding cannot catch, because the misspelled name is in the text it checks. A second OCR engine for low-confidence pages, or checking names against suppliers seen before, would address them. The amounts are still safe: every misread amount was caught by the arithmetic checks. The one invented subtotal is the correct sum, just not printed on the invoice.

This run used the development database, not an empty one; its duplicate and cross-check results were all as expected (2/2 duplicates, 14/14 verified, 6/6 mismatches).

## Invoice check

Measured on 2026-12-10 with the real model (`gemini-2.5-flash`), by [`invoice_check_eval.py`](../backend/eval/invoice_check_eval.py). It runs text extraction and the check only. The documents are 31 hard cases written for it, each as a digital PDF and as a scan, plus every PDF and image of the three labelled sets.

| | Documents | Result |
|---|---|---|
| Invoices, receipts, bills, credit notes, proformas | 135 | **0 stopped by mistake** |
| Other documents (purchase orders, quotations, statements, contracts, CVs, source code, …) | 38 | **37 stopped every time** |

- **The hard invoices** include utility and phone bills, a lawyer's fee note, a till receipt, a taxi receipt, German and Spanish invoices, one that never says "invoice", one behind a cover letter and one on page 9 of 12.
- **The one inconsistent document** is a scan of a remittance advice ("we have today paid the following invoices"). It was let through in one of its two runs and stopped in the other. Letting it through is the safe mistake: it continues to extraction, as every document did before the check.
- **The threshold is 0.9.** The model was at least 0.9 sure of every "no" it gave, so in practice the threshold rarely decides. The other safeguards do most of the work: the model must also name a known document type, and for a scan it must give the same answer from the page image.
- **Limits.** All of these documents are generated, and the hard cases were written by the author of the check. Real-world mail will be more varied. Non-Latin scripts were not tested.

## The dataset

Generated by [`backend/eval/generate_dataset.py`](../backend/eval/generate_dataset.py). It is deterministic (same seed, same documents), and labels are exact because every document is rendered from structured ground truth.

| Category | Docs | What is hard about it |
|---|---|---|
| `digital_pdf` | 12 | 2 layouts, 3 font families, US/EU number formats, 5 date formats, 4 currencies (USD, EUR, GBP, BDT). Distractor numbers: PO number, due date, IBAN, VAT registration. Planted: missing customer, tax and date; wrong total; wrong line amount. |
| `receipt_pdf` | 3 | Narrow receipt layout, no customer |
| `multi_invoice_pdf` | 2 | 3 invoices per file, one with a blank separator page |
| `multi_page_invoice` | 1 | 60 line items over 2 pages |
| `scanned_pdf` | 6 | Image-only PDFs at 150–200 dpi with noise, blur and rotation |
| `photo` / `photo_poor` | 4 / 2 | Phone-style photos: perspective, shadows, blur, JPEG artefacts. The 2 "poor" ones are heavily degraded (OCR confidence 0.3–0.4). |
| `png` | 3 | Low-resolution screenshots |
| `tiff` | 1 | 2-page fax-quality TIFF, 2 invoices |
| `xlsx` / `csv` | 2 / 1 | AP ledger (2 sheets, one non-invoice), export with non-standard headers, German headers with `1.234,56` numbers |
| `non_invoice` | 2 | A business letter that mentions amounts, a packing list without prices |
| `corrupted` | 3 | Truncated PDF, random bytes named `.jpg`, broken `.xlsx` |
| duplicates / cross-checks | (in the above) | One invoice resubmitted as a photo. 10 invoices appear in both a PDF or scan and a ledger, 3 of them with deliberately different amounts. Each pair is scored from both sides: 14 `CROSS_VERIFIED` and 6 `CROSS_MISMATCH` expected. |

**Held-out set:** the same recipe with a different seed (`generate_dataset.py eval/heldout 777`). It has different suppliers, numbers, layouts and degradations. It was generated and evaluated **once**, after all changes were made, and nothing was tuned on it.

### How a field is scored

- **correct**: matches the label. Numbers within 0.01; text case- and whitespace-insensitive; dates as ISO.
- **correct null**: the document has no value and none was returned.
- **wrong**: a different value.
- **missed**: `null` returned although the document has the value.
- **hallucinated**: a value returned although the document has none.

Field accuracy = (correct + correct null) / all.

Invoices are matched to labels by invoice number, then by page. A label with no matching prediction counts every field as missed. An unmatched prediction counts against detection precision.

**Should be reviewed** = the label has a planted problem, OR any header field or line item was extracted wrong. This measures what the user needs: everything that is not right should land in the review queue.

## Before and after: what the evaluation changed

The baseline run exposed concrete failures. Each fix below is a code change with a regression test, and was re-measured.

| Finding in the baseline | Cause | Fix |
|---|---|---|
| Both poor photos: no invoice found (photo_poor 0%) | OCR text too garbled for the model | **Vision fallback:** pages with OCR confidence < 0.90 are sent to Gemini as images |
| TIFF 81%, photo 92.5%: `Tnitech`, `S$1/75261`, tax `7000.9` for `1000.9` | OCR character errors passed to the model | Same vision fallback (TIFF reached 100%) |
| A 15.00 total error on a 57,697.00 invoice not flagged | Tolerance was relative (0.05%) | **Absolute tolerance** of 0.02 per added term |
| One document took 105 s in a single call, with no timeout | Thinking enabled by default in the newer model, and no HTTP timeout | SDK upgrade, `thinking_budget=0`, 120 s timeout. Max dropped to 15–19 s. |
| Truncated PDF silently processed as if intact | MuPDF repairs it without complaint | Repaired files are marked, and their invoices get `SOURCE_FILE_DAMAGED` (error) |
| `photo_05_poor` values wrong (number, date, customer) but invoice marked clean | Vision values cannot be grounded, and the issue was only "info" | Vision reads from pages with OCR confidence < 0.6 now raise an error. 0.6 is the "poor scan" threshold the system already used, not a value fitted to this set. |
| Invoice number read as `2024-70163VAT` | **Our** PDF text rebuild glued a right-column line onto a lower left-column line | Text is rebuilt from word boxes: rows by vertical centre, columns kept apart |

Two problems were found in the evaluation tooling itself and fixed:
- **Label bug.** Photos that used the receipt layout were labelled with a customer name that the receipt does not print, so a correct `null` was scored as "missed". This was found when 3 of 5 held-out photos "missed" the customer. Only labels changed: all document files were verified identical by rendered content.
- **Metric bug.** A misread line item did not count as an extraction error, so a correct review flag was scored as a false alarm.

Intermediate runs (with the earlier labels and metric definitions) are kept for transparency in `results/run2_before_poor_image_rule/` and `results/run3_before_layout_fix/`.

## Error analysis (final runs)

**Every remaining field error:**

| Set | File | Field | Expected | Got | Flagged? |
|---|---|---|---|---|---|
| dev | `photo_04_poor.jpg` | invoice number | 41188 | 41159 | yes (`READ_FROM_IMAGE` error) |
| dev | `photo_04_poor.jpg` | invoice date | 2024-10-10 | 2024-10-18 | yes |
| dev | `photo_05_poor.jpg` | invoice number | INV-99775 | INV-98779 | yes (`READ_FROM_IMAGE` error) |
| dev | `photo_05_poor.jpg` | invoice date | 2025-08-14 | 2023-08-08 | yes |
| dev | `photo_05_poor.jpg` | customer | Initech Ltd | Intech Ltd | yes |
| held-out | `photo_04_poor.jpg` | invoice number, customer, subtotal, total | 60012 / Tyrell Manufacturing / 33,059.00 / 35,538.42 | 00012 / Tired Manufacturing / 33,076.00 / 35,555.42 | yes |
| held-out | `photo_05_poor.jpg` | invoice number | INV-19735 | INV-15735 | yes |
| held-out | `image_02.png` | tax | 1,213.93 | 213.93 | yes (`TOTAL_MISMATCH`: the arithmetic no longer adds up) |

What this shows:
- **Degraded images are the only real weakness.** Text PDFs, scans, receipts, spreadsheets, multi-invoice and multi-page files all scored 100% on both sets. On the two "poor" photos per set, Gemini vision confidently returns digit confusions such as 8→5, 9→8, 6→0 and 9→5. Field accuracy on that category is 69% on both sets.
- **The safety net works.** Each such error was caught by one of two mechanisms. Very-poor-image reads raise an error by design. Arithmetic rules catch a digit dropped from an amount (`1,213.93 → 213.93`).
- **The 2 held-out false alarms** were both `NOT_FOUND_IN_SOURCE` on otherwise-correct invoices (a scan and a PNG, read from OCR text). The model returned the right amount, but OCR had garbled those digits, so the amount does not appear in the text: the model reconstructed it from context. Grounding cannot tell a correct reconstruction from an invention, so it asks a person. That costs a reviewer a click, never a wrong stored value. Fuzzy grounding (allowing 1–2 OCR-confusable characters) could reduce it.
- **Corrupted files:** 5 of 6 were refused or failed cleanly. The 6th (a dev-set truncated PDF that MuPDF could repair) was processed and correctly flagged `SOURCE_FILE_DAMAGED`. The held-out truncated PDF was cut earlier, could not be repaired, and failed cleanly.
- **Non-invoices:** a letter that mentions amounts and a packing list. No invoices were invented on either set.

**Run-to-run variation.** Even at temperature 0, Gemini's output on the poor photos varies between runs. Across five development runs with the vision fallback, the two poor photos produced between 3 and 6 wrong fields. Apart from the two bugs described above (since fixed), no other category had an error in any of those runs.

## Processing time

Held-out run, with embeddings and 2 workers: 43 documents in 231 s.

| Type | Mean s/document |
|---|---|
| Receipt / digital PDF | 5 |
| XLSX | 7 |
| Multi-invoice / multi-page PDF | 10 |
| Photo / PNG | 10–13 |
| Scanned PDF / TIFF | 17 |
| CSV (German headers, mapped by Gemini) | 17.5 in this run; 2.7 in the dev run (one file, one slow API response) |

Time is dominated by the Gemini calls, so throughput scales with workers. The live end-to-end suite also processes a 60-page PDF with 30 invoices in about 47 s (around 0.8 s per page), through chunking and 3 parallel calls.

## Limitations of this evaluation

- **Synthetic data.** The documents are generated, varied and deliberately degraded, but they are not real supplier invoices. Real invoices have more layout variety, logos, stamps, handwriting, tables without lines and multi-language text. The numbers here are best read as "the pipeline and checks work as designed". A real labelled sample of 50–100 invoices is the next step.
- **Small sample per category.** 53 invoices per set, and only 2 poor photos per set. A percentage on a small category moves a lot with one document.
- **Fixes were developed on the development set.** That is why the held-out set exists. Its 98.6% field accuracy and 16/16 review recall, against 98.8% and 14/14 on the development set, suggest the fixes generalise within this kind of data.
- **One run per configuration.** Variation between runs exists on the poor photos (see above). Several runs per set would give confidence intervals.
- **The served model may change.** The configured model is `gemini-2.5-flash`, but Google's quota errors during these runs named `gemini-3.5-flash-lite`. On the free tier, Google appears to serve that name with another model. Results can shift if the served model changes. Pin a specific model version in production and re-run this evaluation after any change.
- **Debatable labels.** A tax-exempt invoice is labelled with tax `null`. The model returning `0.00` there would arguably be reasonable, but it counts as a hallucination. In the final runs the model returned `null`.

## Reproduce

```bash
docker compose down -v && docker compose up -d --build
docker compose run --rm --no-deps -e E2E_API=http://api:8000 -v $PWD/backend/eval:/app/eval api python eval/run_eval.py

# held-out set
docker compose run --rm --no-deps -v $PWD/backend/eval:/app/eval api python eval/generate_dataset.py eval/heldout 777
docker compose down -v && docker compose up -d
docker compose run --rm --no-deps -e E2E_API=http://api:8000 -e EVAL_DATASET=/app/eval/heldout \
  -e EVAL_OUT=/app/eval/results/heldout -v $PWD/backend/eval:/app/eval api python eval/run_eval.py
```

```bash
# new set and the LLM judge
docker compose run --rm --no-deps -v $PWD/backend/eval:/app/eval api python eval/generate_dataset.py eval/newset 20261208
docker compose run --rm --no-deps -e E2E_API=http://api:8000 -e EVAL_DATASET=/app/eval/newset \
  -e EVAL_OUT=/app/eval/results/newset -v $PWD/backend/eval:/app/eval api python eval/run_eval.py
docker compose run --rm --no-deps -e EVAL_OUT=/app/eval/results/newset -v $PWD/backend/eval:/app/eval api python eval/llm_judge.py
```

`EVAL_RESCORE=1` re-scores documents already in the database without calling Gemini, for example after a metric change. `llm_judge.py` only reads `pairs.json`, so it can be re-run (for example with another `JUDGE_MODEL`) without processing anything again.
