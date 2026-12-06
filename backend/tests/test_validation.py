import pytest

from app.validation import needs_review, validate_invoice


def make(**kw):
    inv = {"invoice_number": "INV-1", "invoice_date": "2024-03-15", "supplier_name": "Acme Ltd",
           "customer_name": "Globex", "subtotal": 100.0, "tax": 15.0, "total": 115.0,
           "currency": "USD", "confidence": {}, "ungrounded_fields": [],
           "line_items": [{"description": "Widget", "quantity": 2, "unit_price": 50.0, "amount": 100.0}]}
    inv.update(kw)
    return inv


def codes(inv):
    return {i["code"] for i in validate_invoice(inv)}


def test_clean_invoice_passes():
    issues = validate_invoice(make())
    assert issues == []
    assert not needs_review(issues)


@pytest.mark.parametrize("field,severity", [("invoice_number", "error"), ("total", "error"),
                                            ("supplier_name", "error"), ("currency", "warning")])
def test_missing_fields(field, severity):
    issues = validate_invoice(make(**{field: None}))
    hit = [i for i in issues if i["code"] == "MISSING_FIELD" and i["field"] == field]
    assert hit and hit[0]["severity"] == severity


def test_total_mismatch():
    assert "TOTAL_MISMATCH" in codes(make(total=120.0))


def test_rounding_within_tolerance_is_ok():
    assert "TOTAL_MISMATCH" not in codes(make(total=115.01))


def test_large_invoice_small_keying_error_is_caught():
    # regression: a 0.05% relative tolerance used to accept this 15.00 difference
    inv = make(subtotal=50170.53, tax=7526.58, total=57712.11, line_items=[])
    assert "TOTAL_MISMATCH" in codes(inv)


def test_many_rounded_lines_tolerated():
    items = [{"description": "x", "quantity": 3, "unit_price": 0.33, "amount": 0.99}] * 10
    assert "LINE_ITEMS_SUBTOTAL_MISMATCH" not in codes(make(subtotal=9.95, tax=0, total=9.95, line_items=items))


def test_line_items_dont_match_subtotal():
    inv = make(line_items=[{"description": "A", "quantity": 1, "unit_price": 80, "amount": 80}])
    assert "LINE_ITEMS_SUBTOTAL_MISMATCH" in codes(inv)


def test_line_item_qty_times_price():
    inv = make(line_items=[{"description": "A", "quantity": 3, "unit_price": 50, "amount": 100}])
    assert "LINE_ITEM_MISMATCH" in codes(inv)


def test_line_items_vs_total_when_no_subtotal():
    inv = make(subtotal=None, tax=None, total=90.0)
    assert "LINE_ITEMS_TOTAL_MISMATCH" in codes(inv)


def test_tax_greater_than_subtotal():
    assert "TAX_EXCEEDS_SUBTOTAL" in codes(make(tax=150.0, total=250.0))


def test_negative_and_zero():
    assert "NEGATIVE_AMOUNT" in codes(make(subtotal=-100, tax=-15, total=-115, line_items=[]))
    assert "ZERO_TOTAL" in codes(make(subtotal=0, tax=0, total=0, line_items=[]))


def test_dates():
    assert "FUTURE_DATE" in codes(make(invoice_date="2999-01-01"))
    assert "INVALID_DATE" in codes(make(invoice_date=None, unparsed={"invoice_date": "32/13/2024"}))


def test_ungrounded_value_requires_review():
    issues = validate_invoice(make(ungrounded_fields=["total"]))
    assert any(i["code"] == "NOT_FOUND_IN_SOURCE" for i in issues)
    assert needs_review(issues)


def test_low_confidence_is_warning_only():
    issues = validate_invoice(make(confidence={"supplier_name": 0.4}))
    assert any(i["code"] == "LOW_CONFIDENCE" for i in issues)
    assert not needs_review(issues)


def test_poor_ocr_is_flagged():
    assert "LOW_OCR_QUALITY" in codes(make(min_ocr_confidence=0.4))
