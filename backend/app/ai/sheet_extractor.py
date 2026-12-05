"""Spreadsheet -> invoices.

Gemini sees only the column headers and 5 sample rows, and returns which column holds which
field. pandas then reads every row deterministically. That's fast, cheap, and it can't
hallucinate values: every number comes straight from a cell.
"""
from collections import OrderedDict

from .llm import generate_json
from .normalize import normalize_invoice

HEADER_FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name",
                 "subtotal", "tax", "total", "currency"]
ITEM_FIELDS = ["description", "quantity", "unit_price", "amount"]
ALL = HEADER_FIELDS + ITEM_FIELDS

MAPPING_SCHEMA = {
    "type": "object",
    "properties": {
        "contains_invoice_data": {"type": "boolean"},
        "mapping": {
            "type": "object",
            "properties": {f: {"type": "string", "nullable": True} for f in ALL},
            "required": ALL,
        },
    },
    "required": ["contains_invoice_data", "mapping"],
}

PROMPT = """You map spreadsheet columns to invoice fields.

Columns: {columns}
Sample rows: {sample}

Fields:
- invoice header: invoice_number, invoice_date, supplier_name (seller), customer_name (buyer),
  subtotal (before tax), tax, total (grand total), currency
- line item: description, quantity, unit_price, amount (line total)

For each field return the EXACT column name from the list that holds it, or null if no column
does. Never map one column to two fields. Set contains_invoice_data=false if the sheet is not
invoice / billing / ledger data."""

# used when Gemini is unavailable or for obvious headers
SYNONYMS = {
    "invoice_number": ["invoice_number", "invoice no", "invoice #", "invoice", "inv no", "bill no"],
    "invoice_date": ["invoice_date", "date", "invoice date", "bill date"],
    "supplier_name": ["supplier", "supplier_name", "vendor", "seller"],
    "customer_name": ["customer", "customer_name", "client", "buyer", "bill to"],
    "subtotal": ["subtotal", "sub total", "net", "net amount"],
    "tax": ["tax", "vat", "gst", "tax amount"],
    "total": ["total", "grand total", "amount due", "invoice total", "total amount"],
    "currency": ["currency", "ccy"],
    "description": ["description", "item", "product", "service"],
    "quantity": ["quantity", "qty"],
    "unit_price": ["unit_price", "unit price", "price", "rate"],
    "amount": ["amount", "line total", "line_amount"],
}


def _key(s: str) -> str:
    return "".join(ch for ch in str(s).lower() if ch.isalnum())


def heuristic_mapping(columns: list[str]) -> dict:
    by_key = {_key(c): c for c in columns}
    out, used = {}, set()
    for field, names in SYNONYMS.items():
        out[field] = None
        for n in names:
            c = by_key.get(_key(n))
            if c and c not in used:
                out[field] = c
                used.add(c)
                break
    return out


def llm_mapping(columns: list[str], rows: list[dict]) -> dict | None:
    res = generate_json(PROMPT.format(columns=columns, sample=rows[:5]), MAPPING_SCHEMA)
    if not res.get("contains_invoice_data"):
        return None
    mapping = {f: (c if c in columns else None) for f, c in res["mapping"].items()}
    seen = set()
    for f, c in mapping.items():  # enforce one column -> one field
        if c in seen:
            mapping[f] = None
        elif c:
            seen.add(c)
    return mapping


def rows_to_invoices(rows: list[dict], m: dict, sheet_no: int) -> list[dict]:
    """Rows sharing an invoice number become one invoice; each row may be a line item."""
    get = lambda r, f: r.get(m[f]) if m.get(f) else None  # noqa: E731
    groups: "OrderedDict[str, list[dict]]" = OrderedDict()
    for i, r in enumerate(rows):
        num = get(r, "invoice_number")
        key = str(num).strip() if num not in (None, "") else f"__row{i}"
        groups.setdefault(key, []).append(r)

    invoices = []
    has_items = any(m.get(f) for f in ("description", "quantity", "unit_price", "amount"))
    for key, grp in groups.items():
        inv = {f: next((get(r, f) for r in grp if get(r, f) not in (None, "")), None)
               for f in HEADER_FIELDS}
        inv["line_items"] = [{f: get(r, f) for f in ITEM_FIELDS} for r in grp] if has_items else []
        inv["confidence"] = {f: (1.0 if inv[f] is not None else 0.0) for f in HEADER_FIELDS}
        inv["page_start"] = inv["page_end"] = sheet_no
        inv["ungrounded_fields"] = []
        inv["min_ocr_confidence"] = None
        inv["source"] = "spreadsheet"
        invoices.append(normalize_invoice(inv))
    return invoices


def extract_from_table(columns: list[str], rows: list[dict], sheet_no: int) -> list[dict]:
    if not columns or not rows:
        return []
    mapping = heuristic_mapping(columns)
    if not (mapping["invoice_number"] and (mapping["total"] or mapping["amount"])):
        mapping = llm_mapping(columns, rows)
    if not mapping or not any(mapping.values()):
        return []
    return rows_to_invoices(rows, mapping, sheet_no)
