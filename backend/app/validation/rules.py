"""Per-invoice validation rules (pure functions, no DB, no AI).

Each issue: {code, field, severity, message}. severity "error" -> manual review required,
"warning" -> shown to reviewer but doesn't block, "info" -> FYI (e.g. cross-verified).
"""
from datetime import date

from ..config import settings

REQUIRED = {"invoice_number": "error", "invoice_date": "error", "supplier_name": "error",
            "total": "error", "customer_name": "warning", "currency": "warning",
            "subtotal": "warning", "tax": "warning"}
CHECKED_CONF = ["invoice_number", "invoice_date", "supplier_name", "customer_name",
                "subtotal", "tax", "total", "currency"]


def _issue(code, field, severity, message):
    return {"code": code, "field": field, "severity": severity, "message": message}


def _close(a: float, b: float, tol: float | None = None) -> bool:
    tol = settings.amount_tolerance if tol is None else tol
    return abs(a - b) <= max(tol, abs(b) * 0.0005)  # 2 cents or 0.05% for rounding


def _fmt(v: float) -> str:
    return f"{v:,.2f}"


def check_missing(inv: dict) -> list[dict]:
    return [_issue("MISSING_FIELD", f, sev, f"{f.replace('_', ' ').capitalize()} is missing")
            for f, sev in REQUIRED.items() if inv.get(f) in (None, "")]


def check_numbers(inv: dict) -> list[dict]:
    out = []
    for f in ("subtotal", "tax", "total"):
        v = inv.get(f)
        if v is not None and v < 0:
            out.append(_issue("NEGATIVE_AMOUNT", f, "warning",
                              f"{f} is negative ({_fmt(v)}); credit note?"))
    sub, tax, total = inv.get("subtotal"), inv.get("tax"), inv.get("total")
    if total == 0:
        out.append(_issue("ZERO_TOTAL", "total", "warning", "Total is zero"))
    if sub and tax is not None and sub > 0 and tax > sub:
        out.append(_issue("TAX_EXCEEDS_SUBTOTAL", "tax", "error",
                          f"Tax {_fmt(tax)} is larger than subtotal {_fmt(sub)}"))
    if sub and tax is not None and sub > 0 and tax >= 0:
        rate = tax / sub * 100
        if rate > 50:
            out.append(_issue("UNUSUAL_TAX_RATE", "tax", "warning", f"Tax rate is {rate:.1f}%"))
    for i, it in enumerate(inv.get("line_items") or [], start=1):
        q, p = it.get("quantity"), it.get("unit_price")
        if q is not None and q < 0 or p is not None and p < 0:
            out.append(_issue("NEGATIVE_AMOUNT", f"line_items[{i}]", "warning",
                              f"Line {i} has a negative quantity or price"))
    return out


def check_date(inv: dict) -> list[dict]:
    out = []
    if inv.get("unparsed", {}).get("invoice_date"):
        out.append(_issue("INVALID_DATE", "invoice_date", "error",
                          f"Could not read date '{inv['unparsed']['invoice_date']}'"))
    d = inv.get("invoice_date")
    if d:
        parsed = date.fromisoformat(d)
        if parsed > date.today():
            out.append(_issue("FUTURE_DATE", "invoice_date", "warning", f"Invoice date {d} is in the future"))
        if parsed.year < 2000:
            out.append(_issue("SUSPICIOUS_DATE", "invoice_date", "warning", f"Invoice date {d} is very old"))
    return out


def check_math(inv: dict) -> list[dict]:
    out = []
    items = inv.get("line_items") or []
    for i, it in enumerate(items, start=1):
        q, p, a = it.get("quantity"), it.get("unit_price"), it.get("amount")
        if None not in (q, p, a) and not _close(q * p, a):
            out.append(_issue("LINE_ITEM_MISMATCH", f"line_items[{i}]", "error",
                              f"Line {i}: {q:g} × {_fmt(p)} = {_fmt(q * p)}, but amount is {_fmt(a)}"))

    sub, tax, total = inv.get("subtotal"), inv.get("tax"), inv.get("total")
    amounts = [it["amount"] for it in items if it.get("amount") is not None]
    if amounts and len(amounts) == len(items):
        s = sum(amounts)
        if sub is not None and not _close(s, sub):
            out.append(_issue("LINE_ITEMS_SUBTOTAL_MISMATCH", "subtotal", "error",
                              f"Line items add up to {_fmt(s)}, but subtotal is {_fmt(sub)}"))
        elif sub is None and total is not None and tax is None and not _close(s, total):
            out.append(_issue("LINE_ITEMS_TOTAL_MISMATCH", "total", "error",
                              f"Line items add up to {_fmt(s)}, but total is {_fmt(total)}"))
    if None not in (sub, tax, total) and not _close(sub + tax, total):
        out.append(_issue("TOTAL_MISMATCH", "total", "error",
                          f"Subtotal {_fmt(sub)} + tax {_fmt(tax)} = {_fmt(sub + tax)}, "
                          f"but total is {_fmt(total)}"))
    return out


def check_confidence(inv: dict) -> list[dict]:
    out = []
    thr = settings.review_confidence_threshold
    for f in inv.get("ungrounded_fields") or []:
        out.append(_issue("NOT_FOUND_IN_SOURCE", f, "error",
                          f"Extracted {f.replace('_', ' ')} '{inv.get(f)}' was not found in the document text"))
    flagged = set(inv.get("ungrounded_fields") or [])
    for f in CHECKED_CONF:
        c = (inv.get("confidence") or {}).get(f)
        if inv.get(f) is not None and c is not None and c < thr and f not in flagged:
            out.append(_issue("LOW_CONFIDENCE", f, "warning",
                              f"Low confidence ({c:.0%}) for {f.replace('_', ' ')}"))
    ocr = inv.get("min_ocr_confidence")
    if ocr is not None and ocr < 0.6:
        out.append(_issue("LOW_OCR_QUALITY", None, "warning", f"Poor scan quality (OCR confidence {ocr:.0%})"))
    return out


def validate_invoice(inv: dict) -> list[dict]:
    return (check_missing(inv) + check_numbers(inv) + check_date(inv)
            + check_math(inv) + check_confidence(inv))


def needs_review(issues: list[dict]) -> bool:
    return any(i["severity"] == "error" for i in issues)
