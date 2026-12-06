# InvoiceLens evaluation results

Run: 2026-12-06T12:31:19+00:00 · dataset: 43 documents, 53 labeled invoices

## Headline

| Metric | Value |
|---|---|
| Field accuracy (all fields, all invoices) | **94.3%** |
| Invoice detection recall / precision | 96.2% / 100.0% |
| Document success rate (valid files) | 100.0% (40/40) |
| Document failure rate | 0.0% |
| Hallucination rate (value returned where document has none) | 12.5% |
| Needs-review recall (problem invoices flagged) | 83.3% |
| False review flags on clean invoices | 10.3% |
| Median processing time per document | 8.0 s |
| Corrupted files rejected cleanly | 2/3 |
| Non-invoice documents correctly ignored | 2/2 |

## Field accuracy

| Field | Accuracy | Correct | Correct null | Wrong | Missed | Hallucinated |
|---|---|---|---|---|---|---|
| invoice_number | 94.3% | 50 | 0 | 1 | 2 | 0 |
| invoice_date | 96.2% | 50 | 1 | 0 | 2 | 0 |
| supplier_name | 94.3% | 50 | 0 | 1 | 2 | 0 |
| customer_name | 92.5% | 44 | 5 | 1 | 3 | 0 |
| subtotal | 96.2% | 50 | 1 | 0 | 2 | 0 |
| tax | 90.6% | 48 | 0 | 2 | 2 | 1 |
| total | 94.3% | 50 | 0 | 0 | 3 | 0 |
| currency | 96.2% | 51 | 0 | 0 | 2 | 0 |

Line items: all items exactly right on **75.6%** of 41 invoices; line amount recall 82.9%.

## Field accuracy by document type

| Category | Accuracy |
|---|---|
| csv | 100.0% |
| digital_pdf | 99.0% |
| multi_invoice_pdf | 100.0% |
| multi_page_invoice | 100.0% |
| photo | 92.5% |
| photo_poor | 0.0% |
| png | 95.8% |
| receipt_pdf | 100.0% |
| scanned_pdf | 100.0% |
| tiff | 81.2% |
| xlsx | 100.0% |

## Validation

| Check | Expected | Caught |
|---|---|---|
| DUPLICATE_INVOICE | 2 | 2 |
| TOTAL_MISMATCH | 5 | 4 |
| LINE_ITEM_MISMATCH | 1 | 1 |
| MISSING_FIELD | 1 | 1 |
| CROSS_VERIFIED | 14 | 14 |
| CROSS_MISMATCH | 6 | 4 |

Needs-review confusion: TP 10 · FP 4 · FN 2 · TN 35

False review flags:

- `photo_01.jpg` B-23192: LINE_ITEM_MISMATCH: Line 1: 2 × 594.00 = 1,188.00, but amount is 1,186.20; TOTAL_MISMATCH: Subtotal 18,434.80 + tax 1.38 = 18,436.18, but total is 19,817.41
- `photo_03.jpg` 58509: NOT_FOUND_IN_SOURCE: Extracted subtotal '5567.09' was not found in the document text; NOT_FOUND_IN_SOURCE: Extracted total '5845.44' was not found in the document text
- `image_01.png` 72956: MISSING_FIELD: Total is missing; LINE_ITEM_MISMATCH: Line 1: 10 × 46.32 = 463.20, but amount is 5,463.20
- `fax_batch.tiff` B-36651: TAX_EXCEEDS_SUBTOTAL: Tax 7,000.90 is larger than subtotal 5,004.48; TOTAL_MISMATCH: Subtotal 5,004.48 + tax 7,000.90 = 12,005.38, but total is 6,005.38

## Processing time

Wall clock 264.2 s for the whole set with 2 workers (9.1 documents/min). Per document: mean 11.0 s, median 8.0 s, p95 18.3 s, max 105.5 s; 9.16 s per page over 48 pages.

| Category | Mean s/document |
|---|---|
| csv | 3.1 |
| digital_pdf | 13.1 |
| multi_invoice_pdf | 11.8 |
| multi_page_invoice | 9.2 |
| non_invoice | 5.3 |
| photo | 10.5 |
| photo_poor | 8.8 |
| png | 10.5 |
| receipt_pdf | 4.6 |
| scanned_pdf | 15.5 |
| tiff | 18.3 |
| xlsx | 4.3 |

## Every field error

| File | Field | Outcome | Expected | Got |
|---|---|---|---|---|
| digital_04.pdf | tax | hallucinated | None | 0.0 |
| photo_01.jpg | customer_name | missed | Soylent Foods Ltd | None |
| photo_01.jpg | tax | wrong | 1382.61 | 1.38 |
| photo_02.jpg | supplier_name | wrong | Alpenblick Software GmbH | Alpenblick Software Gmbi |
| photo_04_poor.jpg | (invoice) |  | 41188 | not found |
| photo_05_poor.jpg | (invoice) |  | INV-99775 | not found |
| image_01.png | total | missed | 11018.33 | None |
| fax_batch.tiff | invoice_number | wrong | SI/75261 | S$1/75261 |
| fax_batch.tiff | customer_name | wrong | Initech Ltd | Tnitech Ltd |
| fax_batch.tiff | tax | wrong | 1000.9 | 7000.9 |
