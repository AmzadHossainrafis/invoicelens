"""Clean extracted values into consistent types; never fabricate."""
import re
from datetime import date, datetime

FIELDS_NUM = ("subtotal", "tax", "total")
_CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "৳": "BDT", "₹": "INR", "¥": "JPY"}


def parse_number(v) -> float | None:
    """'1,250.00' / '$1 250,50' / '(12.00)' / 12 -> float; anything unparseable -> None."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return None if v != v else float(v)  # NaN check
    s = str(v).strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")") or s.startswith("-")
    s = re.sub(r"[^\d.,]", "", s)
    if not s:
        return None
    if "," in s and "." in s:
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        s = s.replace(",", ".") if len(tail) in (1, 2) and head.count(",") == 0 else s.replace(",", "")
    try:
        n = float(s)
    except ValueError:
        return None
    return -n if neg else n


def parse_date(v) -> str | None:
    """Return ISO YYYY-MM-DD, or None when it can't be parsed unambiguously."""
    if v is None:
        return None
    if isinstance(v, (date, datetime)):
        return v.strftime("%Y-%m-%d")
    s = str(v).strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", s)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError:
            return None
    for fmt in ("%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def parse_currency(v) -> str | None:
    if not v:
        return None
    s = str(v).strip()
    if s in _CURRENCY_SYMBOLS:
        return _CURRENCY_SYMBOLS[s]
    s = s.upper()
    return s if re.fullmatch(r"[A-Z]{3}", s) else None


def _clean_str(v) -> str | None:
    if v is None:
        return None
    s = re.sub(r"\s+", " ", str(v)).strip()
    return s or None


def normalize_invoice(inv: dict) -> dict:
    conf = inv.setdefault("confidence", {})
    raw_date = inv.get("invoice_date")
    inv["invoice_date"] = parse_date(raw_date)
    if raw_date and not inv["invoice_date"]:
        inv.setdefault("unparsed", {})["invoice_date"] = raw_date
        conf["invoice_date"] = 0
    for f in FIELDS_NUM:
        inv[f] = parse_number(inv.get(f))
    inv["currency"] = parse_currency(inv.get("currency"))
    for f in ("invoice_number", "supplier_name", "customer_name"):
        inv[f] = _clean_str(inv.get(f))
    items = []
    for it in inv.get("line_items") or []:
        item = {"description": _clean_str(it.get("description")),
                "quantity": parse_number(it.get("quantity")),
                "unit_price": parse_number(it.get("unit_price")),
                "amount": parse_number(it.get("amount"))}
        if any(v is not None for v in item.values()):
            items.append(item)
    inv["line_items"] = items
    for k, v in list(conf.items()):
        conf[k] = max(0.0, min(1.0, float(v or 0)))
        if inv.get(k) is None:
            conf[k] = 0.0
    return inv
