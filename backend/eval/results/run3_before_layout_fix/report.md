# InvoiceLens evaluation results

Run: 2026-12-06T12:56:45+00:00 · dataset: 43 documents, 53 labeled invoices

## Headline

| Metric | Value |
|---|---|
| Field accuracy (all fields, all invoices) | **98.6%** |
| Invoice detection recall / precision | 100.0% / 100.0% |
| Document success rate (valid files) | 100.0% (40/40) |
| Document failure rate | 0.0% |
| Hallucination rate (value returned where document has none) | 0.0% |
| Needs-review recall (planted problems + extraction errors flagged) | 93.3% |
| Extraction errors caught by validation | 3/4 invoices |
| False alarms (flagged, nothing actually wrong) | 0.0% (0) |
| Median processing time per document | 7.1 s |
| Corrupted files: rejected / recovered + flagged | 2 / 1 (of 3) |
| Non-invoice documents correctly ignored | 2/2 |

## Field accuracy

| Field | Accuracy | Correct | Correct null | Wrong | Missed | Hallucinated |
|---|---|---|---|---|---|---|
| invoice_number | 94.3% | 50 | 0 | 3 | 0 | 0 |
| invoice_date | 96.2% | 50 | 1 | 2 | 0 | 0 |
| supplier_name | 100.0% | 53 | 0 | 0 | 0 | 0 |
| customer_name | 98.1% | 47 | 5 | 0 | 1 | 0 |
| subtotal | 100.0% | 52 | 1 | 0 | 0 | 0 |
| tax | 100.0% | 52 | 1 | 0 | 0 | 0 |
| total | 100.0% | 53 | 0 | 0 | 0 | 0 |
| currency | 100.0% | 53 | 0 | 0 | 0 | 0 |

Line items: all items exactly right on **97.7%** of 43 invoices; line amount recall 97.7%.

## Field accuracy by document type

| Category | Accuracy |
|---|---|
| csv | 100.0% |
| digital_pdf | 99.0% |
| multi_invoice_pdf | 100.0% |
| multi_page_invoice | 100.0% |
| photo | 97.5% |
| photo_poor | 75.0% |
| png | 100.0% |
| receipt_pdf | 100.0% |
| scanned_pdf | 100.0% |
| tiff | 100.0% |
| xlsx | 100.0% |

## Validation

| Check | Expected | Caught |
|---|---|---|
| DUPLICATE_INVOICE | 2 | 2 |
| TOTAL_MISMATCH | 5 | 5 |
| LINE_ITEM_MISMATCH | 1 | 1 |
| MISSING_FIELD | 1 | 1 |
| CROSS_VERIFIED | 14 | 14 |
| CROSS_MISMATCH | 6 | 6 |

Needs-review confusion (positive = planted problem or extraction error): TP 14 · FP 0 · FN 1 · TN 38

Extraction path: {'llm': 28, 'vision': 12, 'spreadsheet': 13}


## Processing time

Wall clock 197.5 s for the whole set with 2 workers (12.2 documents/min). Per document: mean 8.2 s, median 7.1 s, p95 15.1 s, max 16.3 s; 6.82 s per page over 48 pages.

| Category | Mean s/document |
|---|---|
| csv | 3.8 |
| digital_pdf | 4.8 |
| multi_invoice_pdf | 10.8 |
| multi_page_invoice | 10.4 |
| non_invoice | 5.6 |
| photo | 9.3 |
| photo_poor | 10.2 |
| png | 9.5 |
| receipt_pdf | 4.5 |
| scanned_pdf | 14.6 |
| tiff | 15.9 |
| xlsx | 4.6 |

## Every field error

| File | Field | Outcome | Expected | Got |
|---|---|---|---|---|
| digital_06.pdf | invoice_number | wrong | 2024-70163 | 2024-70163VAT |
| photo_01.jpg | customer_name | missed | Soylent Foods Ltd | None |
| photo_04_poor.jpg | invoice_number | wrong | 41188 | 41159 |
| photo_04_poor.jpg | invoice_date | wrong | 2024-10-10 | 2024-10-18 |
| photo_05_poor.jpg | invoice_number | wrong | INV-99775 | INV-98779 |
| photo_05_poor.jpg | invoice_date | wrong | 2025-08-14 | 2023-09-08 |
