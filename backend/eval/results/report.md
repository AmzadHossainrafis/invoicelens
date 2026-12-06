# InvoiceLens evaluation results

Run: 2026-12-06T13:38:15+00:00 · dataset: 43 documents, 53 labeled invoices

## Headline

| Metric | Value |
|---|---|
| Field accuracy (all fields, all invoices) | **98.8%** |
| Invoice detection recall / precision | 100.0% / 100.0% |
| Document success rate (valid files) | 100.0% (40/40) |
| Document failure rate | 0.0% |
| Hallucination rate (value returned where document has none) | 0.0% |
| Needs-review recall (planted problems + extraction errors flagged) | 100.0% |
| Extraction errors caught by validation | 2/2 invoices |
| False alarms (flagged, nothing actually wrong) | 0.0% (0) |
| Median processing time per document | 7.1 s |
| Corrupted files: rejected / recovered + flagged | 2 / 1 (of 3) |
| Non-invoice documents correctly ignored | 2/2 |

## Field accuracy

| Field | Accuracy | Correct | Correct null | Wrong | Missed | Hallucinated |
|---|---|---|---|---|---|---|
| invoice_number | 96.2% | 51 | 0 | 2 | 0 | 0 |
| invoice_date | 96.2% | 50 | 1 | 2 | 0 | 0 |
| supplier_name | 100.0% | 53 | 0 | 0 | 0 | 0 |
| customer_name | 98.1% | 46 | 6 | 1 | 0 | 0 |
| subtotal | 100.0% | 52 | 1 | 0 | 0 | 0 |
| tax | 100.0% | 52 | 1 | 0 | 0 | 0 |
| total | 100.0% | 53 | 0 | 0 | 0 | 0 |
| currency | 100.0% | 53 | 0 | 0 | 0 | 0 |

Line items: all items exactly right on **97.7%** of 43 invoices; line amount recall 97.7%.

## Field accuracy by document type

| Category | Accuracy |
|---|---|
| csv | 100.0% |
| digital_pdf | 100.0% |
| multi_invoice_pdf | 100.0% |
| multi_page_invoice | 100.0% |
| photo | 100.0% |
| photo_poor | 68.8% |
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

Needs-review confusion (positive = planted problem or extraction error): TP 14 · FP 0 · FN 0 · TN 39

Extraction path: {'llm': 28, 'vision': 12, 'spreadsheet': 13}


## Processing time

Wall clock 167.0 s for the whole set with 2 workers (14.4 documents/min). Per document: mean 6.8 s, median 7.1 s, p95 13.6 s, max 15.1 s; 5.67 s per page over 48 pages.

| Category | Mean s/document |
|---|---|
| csv | 2.7 |
| digital_pdf | 3.8 |
| multi_invoice_pdf | 8.2 |
| multi_page_invoice | 8.9 |
| non_invoice | 4.8 |
| photo | 7.8 |
| photo_poor | 8.2 |
| png | 8.1 |
| receipt_pdf | 3.0 |
| scanned_pdf | 13.1 |
| tiff | 15.1 |
| xlsx | 3.3 |

## Every field error

| File | Field | Outcome | Expected | Got |
|---|---|---|---|---|
| photo_04_poor.jpg | invoice_number | wrong | 41188 | 41159 |
| photo_04_poor.jpg | invoice_date | wrong | 2024-10-10 | 2024-10-18 |
| photo_05_poor.jpg | invoice_number | wrong | INV-99775 | INV-98779 |
| photo_05_poor.jpg | invoice_date | wrong | 2025-08-14 | 2023-08-08 |
| photo_05_poor.jpg | customer_name | wrong | Initech Ltd | Intech Ltd |
