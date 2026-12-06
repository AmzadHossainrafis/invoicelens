# InvoiceLens evaluation results

Run: 2026-12-06T13:20:34+00:00 · dataset: 43 documents, 53 labeled invoices

## Headline

| Metric | Value |
|---|---|
| Field accuracy (all fields, all invoices) | **98.6%** |
| Invoice detection recall / precision | 100.0% / 100.0% |
| Document success rate (valid files) | 100.0% (40/40) |
| Document failure rate | 0.0% |
| Hallucination rate (value returned where document has none) | 0.0% |
| Needs-review recall (planted problems + extraction errors flagged) | 100.0% |
| Extraction errors caught by validation | 4/4 invoices |
| False alarms (flagged, nothing actually wrong) | 5.4% (2) |
| Median processing time per document | 9.7 s |
| Corrupted files: rejected / recovered + flagged | 3 / 0 (of 3) |
| Non-invoice documents correctly ignored | 2/2 |

## Field accuracy

| Field | Accuracy | Correct | Correct null | Wrong | Missed | Hallucinated |
|---|---|---|---|---|---|---|
| invoice_number | 96.2% | 51 | 0 | 2 | 0 | 0 |
| invoice_date | 100.0% | 52 | 1 | 0 | 0 | 0 |
| supplier_name | 100.0% | 53 | 0 | 0 | 0 | 0 |
| customer_name | 98.1% | 45 | 7 | 1 | 0 | 0 |
| subtotal | 98.1% | 51 | 1 | 1 | 0 | 0 |
| tax | 98.1% | 51 | 1 | 1 | 0 | 0 |
| total | 98.1% | 52 | 0 | 1 | 0 | 0 |
| currency | 100.0% | 53 | 0 | 0 | 0 | 0 |

Line items: all items exactly right on **93.0%** of 43 invoices; line amount recall 95.3%.

## Field accuracy by document type

| Category | Accuracy |
|---|---|
| csv | 100.0% |
| digital_pdf | 100.0% |
| multi_invoice_pdf | 100.0% |
| multi_page_invoice | 100.0% |
| photo | 100.0% |
| photo_poor | 68.8% |
| png | 95.8% |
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

Needs-review confusion (positive = planted problem or extraction error): TP 16 · FP 2 · FN 0 · TN 35

Extraction path: {'llm': 28, 'vision': 12, 'spreadsheet': 13}

False alarms (flagged although nothing was wrong):

- `scan_04.pdf` 72436: NOT_FOUND_IN_SOURCE: Extracted tax '2485.09' was not found in the document text
- `image_01.png` INV-61917: NOT_FOUND_IN_SOURCE: Extracted total '10402.16' was not found in the document text

## Processing time

Wall clock 230.7 s for the whole set with 2 workers (10.4 documents/min). Per document: mean 9.5 s, median 9.7 s, p95 17.5 s, max 19.2 s; 7.93 s per page over 48 pages.

| Category | Mean s/document |
|---|---|
| csv | 17.5 |
| digital_pdf | 4.8 |
| multi_invoice_pdf | 10.0 |
| multi_page_invoice | 10.0 |
| non_invoice | 8.5 |
| photo | 10.4 |
| photo_poor | 10.5 |
| png | 12.7 |
| receipt_pdf | 5.1 |
| scanned_pdf | 16.9 |
| tiff | 16.5 |
| xlsx | 7.1 |

## Every field error

| File | Field | Outcome | Expected | Got |
|---|---|---|---|---|
| photo_04_poor.jpg | invoice_number | wrong | 60012 | 00012 |
| photo_04_poor.jpg | customer_name | wrong | Tyrell Manufacturing | Tired Manufacturing |
| photo_04_poor.jpg | subtotal | wrong | 33059.0 | 33076.0 |
| photo_04_poor.jpg | total | wrong | 35538.42 | 35555.42 |
| photo_05_poor.jpg | invoice_number | wrong | INV-19735 | INV-15735 |
| image_02.png | tax | wrong | 1213.93 | 213.93 |
