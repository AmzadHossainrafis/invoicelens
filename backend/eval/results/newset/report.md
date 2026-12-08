# InvoiceLens evaluation results

Run: 2026-12-08T15:23:04+00:00 · dataset: 43 documents, 53 labeled invoices

## Headline

| Metric | Value |
|---|---|
| Field accuracy (all fields, all invoices) | **96.2%** |
| Invoice detection recall / precision | 98.1% / 100.0% |
| Document success rate (valid files) | 97.5% (39/40) |
| Document failure rate | 2.5% |
| Hallucination rate (value returned where document has none) | 9.1% |
| Needs-review recall (planted problems + extraction errors flagged) | 77.8% |
| Extraction errors caught by validation | 2/6 invoices |
| False alarms (flagged, nothing actually wrong) | 0.0% (0) |
| Median processing time per document | 6.1 s |
| Corrupted files: rejected / recovered + flagged | 2 / 1 (of 3) |
| Non-invoice documents correctly ignored | 2/2 |

## Field accuracy

| Field | Accuracy | Correct | Correct null | Wrong | Missed | Hallucinated |
|---|---|---|---|---|---|---|
| invoice_number | 96.2% | 51 | 0 | 1 | 1 | 0 |
| invoice_date | 96.2% | 50 | 1 | 1 | 1 | 0 |
| supplier_name | 96.2% | 51 | 0 | 1 | 1 | 0 |
| customer_name | 96.2% | 43 | 8 | 2 | 0 | 0 |
| subtotal | 94.3% | 50 | 0 | 1 | 1 | 1 |
| tax | 96.2% | 50 | 1 | 1 | 1 | 0 |
| total | 96.2% | 51 | 0 | 1 | 1 | 0 |
| currency | 98.1% | 52 | 0 | 0 | 1 | 0 |

Line items: all items exactly right on **95.2%** of 42 invoices; line amount recall 97.6%.

## Field accuracy by document type

| Category | Accuracy |
|---|---|
| csv | 100.0% |
| digital_pdf | 99.0% |
| multi_invoice_pdf | 100.0% |
| multi_page_invoice | 100.0% |
| photo | 100.0% |
| photo_poor | 25.0% |
| png | 95.8% |
| receipt_pdf | 100.0% |
| scanned_pdf | 95.8% |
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

Needs-review confusion (positive = planted problem or extraction error): TP 14 · FP 0 · FN 4 · TN 34

Extraction path: {'llm': 30, 'vision': 9, 'spreadsheet': 13}


## Processing time

Wall clock 187.2 s for the whole set with 2 workers (12.5 documents/min). Per document: mean 8.1 s, median 6.1 s, p95 16.6 s, max 17.8 s; 6.73 s per page over 47 pages.

| Category | Mean s/document |
|---|---|
| csv | 3.6 |
| digital_pdf | 4.8 |
| multi_invoice_pdf | 6.2 |
| multi_page_invoice | 10.1 |
| non_invoice | 6.0 |
| photo | 10.2 |
| photo_poor | 10.3 |
| png | 8.4 |
| receipt_pdf | 4.9 |
| scanned_pdf | 15.4 |
| tiff | 17.8 |
| xlsx | 4.3 |

## Failed documents

- `photo_04_poor.jpg`: The image can't be read: too blurry to read; low resolution (256×357 px); low contrast (faint or washed out). Take a new photo or scan and upload it again

## Every field error

| File | Field | Outcome | Expected | Got |
|---|---|---|---|---|
| digital_04.pdf | subtotal | hallucinated | None | 31.05 |
| scan_01.pdf | supplier_name | wrong | Chittagong Steel Fabricators | Chittagong Steet Fabricators |
| scan_05.pdf | customer_name | wrong | Cyberdyne Systems | Gyberdyne Systems |
| photo_04_poor.jpg | (invoice) |  | 2024-30588 | not found |
| photo_05_poor.jpg | invoice_number | wrong | INV-94434 | INV-3441a |
| photo_05_poor.jpg | invoice_date | wrong | 2025-08-20 | 2025-08-29 |
| photo_05_poor.jpg | subtotal | wrong | 18820.21 | 18830.21 |
| photo_05_poor.jpg | tax | wrong | 3764.04 | 3766.04 |
| photo_05_poor.jpg | total | wrong | 22584.25 | 22596.25 |
| image_01.png | customer_name | wrong | Acme Holdings plc | Acme Holdings pic |
