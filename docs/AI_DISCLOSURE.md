# AI use disclosure

This project used AI in two different ways, and they are kept apart here:

1. **AI inside the product.** InvoiceLens calls Google Gemini at runtime to read invoices and to power semantic search. When Gemini fails, it can send the same request to Anthropic Claude instead (optional).
2. **AI used to build the product.** Most of the code, tests and documentation were written with an AI coding assistant, working under my direction.

## 1. AI inside InvoiceLens (runtime)

| Use | Model | Where |
|---|---|---|
| Field extraction from document text | `gemini-2.5-flash`, temperature 0, JSON schema output, thinking disabled (`thinking_budget=0`) | `backend/app/ai/extractor.py` |
| Field extraction from page images (poor scans and photos only) | `gemini-2.5-flash` with image input | `backend/app/ai/extractor.py` (`extract_invoices_vision`) |
| Mapping unusual spreadsheet headers to invoice fields | `gemini-2.5-flash` (headers + 3 sample rows only) | `backend/app/ai/sheet_extractor.py` |
| Semantic search embeddings | `gemini-embedding-001`, 768 dimensions | `backend/app/ai/embeddings.py` |
| Fallback for the three generation uses above, only when Gemini fails and `ANTHROPIC_API_KEY` is set | `claude-haiku-5-5`, structured JSON output against the same schema (converted to JSON Schema), thinking disabled; the same prompts and page images | `backend/app/ai/fallback.py` |

The model is never the final authority. Every value it returns is checked by ordinary code:
- grounding: the value must appear in the source text;
- arithmetic and consistency rules;
- cross-document checks.

Anything that fails is flagged for a person to review instead of being stored silently. OCR (Tesseract), PDF text extraction, spreadsheet parsing, validation, cross-checks and keyword search do not use AI.

### Prompts used by the system

The source files are authoritative. These are the prompts as of this commit.

**Extraction rules** (shared by the text and vision prompts, `_TASK` in `extractor.py`):

```text
For EVERY invoice/receipt found, return:
- page_start / page_end: the pages it occupies
- invoice_number, invoice_date (format YYYY-MM-DD), supplier_name (the seller / issuer),
  customer_name (the buyer / bill-to), subtotal (before tax), tax (total tax amount),
  total (grand total / amount due), currency (ISO 4217 code like USD, EUR, BDT)
- line_items: each billed row with description, quantity, unit_price, amount
- confidence: for each field a number 0..1 for how sure you are it is correct

STRICT RULES:
1. NEVER invent, guess or calculate a value that is not printed in the document. If a field is not
   clearly present, return null and confidence 0. Do NOT compute a missing total or tax.
2. Copy the invoice number exactly as printed.
3. Amounts are plain numbers without symbols or thousands separators (1,250.00 -> 1250.00;
   European 1.250,00 -> 1250.00).
4. Infer currency only from an explicit symbol or code ($ alone -> USD, € -> EUR, £ -> GBP,
   ৳ -> BDT). If ambiguous, return null.
5. If dates are ambiguous (e.g. 03/04/2024) use the document's locale clues; if none, lower confidence.
6. The invoice date is the issue date: never use a due date, delivery date or PO date instead.
7. Lower the confidence when the document is hard to read.
8. If the document contains no invoice or receipt, return {"invoices": []}.
```

**Text extraction prompt** (`PROMPT`):

```text
You are a meticulous financial document extraction engine.

The text below comes from a business document (digital text or OCR, possibly noisy).
Pages are marked with "=== PAGE n ===". The text may contain zero, one, or many invoices or
receipts; a single invoice can span several pages.

<extraction rules above>

DOCUMENT TEXT:
{text}
```

**Vision prompt** (`VISION_PROMPT`; sent after the page images, each labelled `=== PAGE n ===`):

```text
You are a meticulous financial document extraction engine.

The images above are pages of a business document: scans or phone photos, possibly
skewed, blurred or badly lit. Each image follows its label "=== PAGE n ===". They may
contain zero, one, or many invoices or receipts; one invoice can span several pages.
Read the values directly from the images.

<extraction rules above>
```

**Spreadsheet header mapping** (`sheet_extractor.py`):

```text
You map spreadsheet columns to invoice fields.

Columns: {columns}
Sample rows: {sample}

Fields:
- invoice header: invoice_number, invoice_date, supplier_name (seller), customer_name (buyer),
  subtotal (before tax), tax, total (grand total), currency
- line item: description, quantity, unit_price, amount (line total)

For each field return the EXACT column name from the list that holds it, or null if no column
does. Never map one column to two fields. Set contains_invoice_data=false if the sheet is not
invoice / billing / ledger data.
```

The response schema (`INVOICE_SCHEMA`) makes every field nullable, so "not present" can always be expressed as `null` rather than a guess.

### Prompt changes driven by evaluation

- Rule 6 (issue date, never due date or PO date) was added on Day 5. Real invoices, and the evaluation documents, often print a due date and a PO date next to the issue date.
- Thinking was disabled after one document took 105 s on a single call. Extraction is reading, not reasoning, and accuracy did not drop: see [EVALUATION.md](EVALUATION.md).

### AI in the evaluation

The evaluation uses an LLM as a second scorer: `gemini-3.8-flash` judges each extracted invoice against its label ([`backend/eval/llm_judge.py`](../backend/eval/llm_judge.py)). It is checked first on control cases with known answers, and its verdicts are compared with the code rules. See [EVALUATION.md](EVALUATION.md#new-golden-set-and-llm-as-a-judge-2026-12-08). Only the synthetic labels and extracted values are sent to it.

## 2. AI used to build InvoiceLens (development)

**Tool:** Claude Code (Anthropic), model Claude Opus 5.5, used in a terminal and VS Code over the five-day assignment, then for follow-up work: a project review and its fixes, upload guardrails, monitoring, CI/CD and this documentation.

**How the work was split.** *(Author: please check and adjust this section so it describes your own part accurately.)*

| | Me | AI assistant |
|---|---|---|
| Requirements and plan | Read the brief, asked for a breakdown of core components and the shortest path, chose priorities | Proposed the component breakdown, architecture and day-by-day plan |
| Key decisions | Project name, Gemini as the LLM, Docker-based setup, scope of each day | Suggested options and trade-offs |
| Code | Directed the work, ran and tried the system, asked for testing at each stage | Wrote most of the backend, frontend, tests, evaluation tooling and docs |
| Verification | Reviewed results and the running app | Ran unit, API, end-to-end, browser (Playwright) and evaluation tests, and fixed what they found |

**Typical instructions given to the assistant** (paraphrased from the session):
- "Read this [assignment PDF]. Identify the core components and the core requirements, give me a plan and the shortest path. What should I focus on, and where can you help me?"
- "Docker is not installed, please set this up. I'm planning to use Gemini."
- "Test all you have done" / "test whatever you have done" (asked repeatedly at each stage)
- "Is there any front end?" and "give me the link to test"
- "Sure, start" (Day 5: evaluation, documentation, walkthrough)
- After the assignment: "evaluate this", then "fix 1-4 and push"
- "Add some guardrails: after uploading the document check 1. image quality (you can use cv2) 2. corrupted files", then "add a new guardrail for unsupported file uploads"
- "I want to use Grafana and Prometheus for monitoring; the backend must have VM usage and API endpoint hit count", then "add monitoring for input token and output token count"
- "Add a GitHub Actions CI/CD which will test all the endpoints, then create a Docker image and push it to Docker Hub"
- "Update the documentation PDF and README; provide a simple graphical explanation of what happens in this app"

**Problems the AI-written code had, found by testing rather than assumed correct.** Each one has a regression test now.
- Relative amount tolerance hid a 15.00 error on a 57,697.00 invoice. Replaced with an absolute tolerance.
- Approving a duplicate invoice silently un-approved it on re-validation.
- Error messages leaked server file paths and stored file names.
- A worker crash left documents stuck in "processing" forever. Fixed with locks, a heartbeat and a recovery loop.
- PDF text reconstruction glued two columns together (`2024-70163VAT`), producing a wrong invoice number.
- A thread-safety bug after an SDK upgrade: parallel threads created duplicate Gemini clients, and one closed the connection pool under the others.
- A truncated PDF was silently "repaired" and processed as if intact. It is now flagged.
- Found by the post-assignment review: a duplicate invoice inside one document got its duplicate issue twice; a correction of `NaN` crashed the API with a 500; scheduled retries never ran because the worker had no scheduler; and "reprocess failed" could re-queue a document that was already running.
- Monitoring: test runs wrote their counters into the live metrics (tests now use their own Redis database), and the worker count included workers that had been killed (now only workers with a recent heartbeat count).
- In the evaluation dataset generator (also AI-written), receipt-style photos were labelled with a customer name that the image does not show. Only the labels were wrong; the documents were unchanged.

**What was not delegated.** I chose the scope and stack, and judged whether the results were acceptable. All metrics in this repository come from real runs; none were estimated or written by hand.

## Data and privacy

- Invoice content is sent to the Gemini API for extraction and embeddings. For real customer data this needs a paid tier with data-use terms suitable for financial documents.
- With `ANTHROPIC_API_KEY` set, the content of documents Gemini fails on is also sent to the Anthropic API. Leave the key empty to keep all data with one provider.
- Logs never contain document text, extracted values, file names or keys; documents are identified by id.
- The evaluation dataset is fully synthetic (generated by `backend/eval/generate_dataset.py`). No real invoices or personal data were used.
- The API key is read from `.env`, which is git-ignored. It is never sent to the browser; the Next.js server adds it to API calls.
