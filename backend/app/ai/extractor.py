"""Invoice extraction from page text (PDFs, scans, images).

Big documents are split into chunks of pages that are sent to Gemini in parallel. Each
returned value is then checked against the source text ("grounding"). A value that
doesn't appear in the text gets low confidence, so a hallucinated value is flagged
for review instead of being trusted.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from ..config import settings
from ..logging_setup import run_in_context
from .llm import generate_json
from .normalize import normalize_invoice

FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name",
          "subtotal", "tax", "total", "currency"]
MAX_CHUNK_CHARS = 30_000
MAX_CHUNK_PAGES = 10

_nullable = lambda t: {"type": t, "nullable": True}  # noqa: E731

INVOICE_SCHEMA = {
    "type": "object",
    "properties": {
        "invoices": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "page_start": {"type": "integer"},
                    "page_end": {"type": "integer"},
                    "invoice_number": _nullable("string"),
                    "invoice_date": _nullable("string"),
                    "supplier_name": _nullable("string"),
                    "customer_name": _nullable("string"),
                    "subtotal": _nullable("number"),
                    "tax": _nullable("number"),
                    "total": _nullable("number"),
                    "currency": _nullable("string"),
                    "line_items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "description": _nullable("string"),
                                "quantity": _nullable("number"),
                                "unit_price": _nullable("number"),
                                "amount": _nullable("number"),
                            },
                        },
                    },
                    "confidence": {
                        "type": "object",
                        "properties": {f: {"type": "number"} for f in FIELDS},
                        "required": FIELDS,
                    },
                },
                "required": ["page_start", "page_end", "line_items", "confidence"] + FIELDS,
            },
        }
    },
    "required": ["invoices"],
}

_TASK = """For EVERY invoice/receipt found, return:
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
8. If the document contains no invoice or receipt, return {"invoices": []}."""

PROMPT = ("You are a meticulous financial document extraction engine.\n\n"
          "The text below comes from a business document (digital text or OCR, possibly noisy).\n"
          'Pages are marked with "=== PAGE n ===". The text may contain zero, one, or many invoices or\n'
          "receipts; a single invoice can span several pages.\n\n"
          + _TASK.replace("{", "{{").replace("}", "}}") + "\n\nDOCUMENT TEXT:\n{text}")

VISION_PROMPT = ("You are a meticulous financial document extraction engine.\n\n"
                 "The images above are pages of a business document: scans or phone photos, possibly\n"
                 'skewed, blurred or badly lit. Each image follows its label "=== PAGE n ===". They may\n'
                 "contain zero, one, or many invoices or receipts; one invoice can span several pages.\n"
                 "Read the values directly from the images.\n\n" + _TASK)


@dataclass
class PageText:
    page_no: int
    text: str
    ocr_confidence: float | None = None


def chunk_pages(pages: list[PageText]) -> list[list[PageText]]:
    chunks, cur, size = [], [], 0
    for p in pages:
        if not p.text.strip():
            continue
        if cur and (size + len(p.text) > MAX_CHUNK_CHARS or len(cur) >= MAX_CHUNK_PAGES):
            chunks.append(cur)
            cur, size = [], 0
        cur.append(p)
        size += len(p.text)
    if cur:
        chunks.append(cur)
    return chunks


def _render(chunk: list[PageText]) -> str:
    return "\n\n".join(f"=== PAGE {p.page_no} ===\n{p.text}" for p in chunk)


def _extract_chunk(chunk: list[PageText]) -> list[dict]:
    first, last = chunk[0].page_no, chunk[-1].page_no
    result = generate_json(PROMPT.format(text=_render(chunk)), INVOICE_SCHEMA)
    invoices = []
    for inv in result.get("invoices", []):
        # keep page numbers inside this chunk even if the model drifts
        inv["page_start"] = min(max(inv.get("page_start") or first, first), last)
        inv["page_end"] = min(max(inv.get("page_end") or inv["page_start"], inv["page_start"]), last)
        invoices.append(inv)
    return invoices


def _same_invoice(a: dict, b: dict) -> bool:
    na, nb = a.get("invoice_number"), b.get("invoice_number")
    if na and nb:
        return _norm_id(na) == _norm_id(nb)
    # continuation page without a number, right after the previous invoice
    return nb is None and b["page_start"] == a["page_end"] + 1 and b.get("total") is None


def _merge(a: dict, b: dict) -> dict:
    out = dict(a)
    out["page_end"] = max(a["page_end"], b["page_end"])
    for f in FIELDS:
        if out.get(f) is None and b.get(f) is not None:
            out[f] = b[f]
            out["confidence"][f] = b["confidence"].get(f, 0)
    out["line_items"] = (a.get("line_items") or []) + (b.get("line_items") or [])
    return out


def merge_across_chunks(per_chunk: list[list[dict]]) -> list[dict]:
    merged: list[dict] = []
    for invoices in per_chunk:
        for i, inv in enumerate(invoices):
            if i == 0 and merged and _same_invoice(merged[-1], inv):
                merged[-1] = _merge(merged[-1], inv)
            else:
                merged.append(inv)
    return merged


# ---------- grounding: is the value really in the source text? ----------

def _norm_id(s: str) -> str:
    return re.sub(r"[^0-9a-z]", "", str(s).lower())


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text.lower())


def amount_variants(v: float) -> set[str]:
    us = f"{v:,.2f}"
    eu = us.replace(",", "_").replace(".", ",").replace("_", ".")
    out = {us, f"{v:.2f}", eu, f"{v:.2f}".replace(".", ",")}
    if float(v).is_integer():
        out |= {f"{int(v):,}", str(int(v))}
    return out


def is_grounded(field: str, value, text: str) -> bool:
    if value is None:
        return True
    squashed = _squash(text)
    if field in ("subtotal", "tax", "total"):
        return any(_squash(s) in squashed for s in amount_variants(float(value)))
    if field == "invoice_number":
        return _norm_id(value) in _norm_id(text)
    if field in ("supplier_name", "customer_name"):
        words = [w for w in re.findall(r"[a-z0-9]{3,}", str(value).lower())]
        if not words:
            return True
        hits = sum(1 for w in words if w in text.lower())
        return hits / len(words) >= 0.5
    return True


def ground(inv: dict, text: str) -> dict:
    ungrounded = [f for f in FIELDS if not is_grounded(f, inv.get(f), text)]
    for f in ungrounded:
        inv["confidence"][f] = min(inv["confidence"].get(f, 0), 0.3)
    inv["ungrounded_fields"] = ungrounded
    return inv


VISION_PAGES_PER_CALL = 4


def _extract_vision_chunk(chunk: list[tuple[int, bytes]]) -> list[dict]:
    from google.genai import types
    parts = []
    for page_no, jpeg in chunk:
        parts += [f"=== PAGE {page_no} ===", types.Part.from_bytes(data=jpeg, mime_type="image/jpeg")]
    first, last = chunk[0][0], chunk[-1][0]
    result = generate_json(parts + [VISION_PROMPT], INVOICE_SCHEMA)
    out = []
    for inv in result.get("invoices", []):
        inv["page_start"] = min(max(inv.get("page_start") or first, first), last)
        inv["page_end"] = min(max(inv.get("page_end") or inv["page_start"], inv["page_start"]), last)
        out.append(inv)
    return out


def extract_invoices_vision(images: list[tuple[int, bytes]], ocr: dict[int, PageText]) -> list[dict]:
    """Gemini reads page images directly (for scans whose OCR text is unreliable).

    The OCR text is too noisy to be a hard grounding reference here: a value missing from it
    is more often an OCR misread than a hallucination. So ungrounded values only get their
    confidence capped (-> LOW_CONFIDENCE warning) instead of a NOT_FOUND_IN_SOURCE error."""
    chunks = [images[i:i + VISION_PAGES_PER_CALL] for i in range(0, len(images), VISION_PAGES_PER_CALL)]
    with ThreadPoolExecutor(max_workers=settings.llm_concurrency) as pool:
        per_chunk = list(pool.map(run_in_context(_extract_vision_chunk), chunks))
    out = []
    for inv in merge_across_chunks(per_chunk):
        span = [ocr[n] for n in range(inv["page_start"], inv["page_end"] + 1) if n in ocr]
        text = "\n".join(p.text for p in span)
        for f in FIELDS:
            if not is_grounded(f, inv.get(f), text):
                inv["confidence"][f] = min(inv["confidence"].get(f, 0), 0.6)
        inv["ungrounded_fields"] = []
        inv = normalize_invoice(inv)
        confs = [p.ocr_confidence for p in span if p.ocr_confidence is not None]
        inv["min_ocr_confidence"] = min(confs) if confs else None
        inv["source"] = "vision"
        out.append(inv)
    return out


def extract_invoices(pages: list[PageText]) -> list[dict]:
    chunks = chunk_pages(pages)
    if not chunks:
        return []
    with ThreadPoolExecutor(max_workers=settings.llm_concurrency) as pool:
        per_chunk = list(pool.map(run_in_context(_extract_chunk), chunks))
    by_page = {p.page_no: p for p in pages}
    out = []
    for inv in merge_across_chunks(per_chunk):
        span = [by_page[n] for n in range(inv["page_start"], inv["page_end"] + 1) if n in by_page]
        text = "\n".join(p.text for p in span)
        ocr = [p.ocr_confidence for p in span if p.ocr_confidence is not None]
        inv = normalize_invoice(ground(inv, text))
        inv["min_ocr_confidence"] = min(ocr) if ocr else None
        inv["source"] = "llm"
        out.append(inv)
    return out
