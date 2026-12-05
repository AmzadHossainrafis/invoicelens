"""AI extraction tests with Gemini mocked, so they're fast, free, and deterministic.
Real-model accuracy is measured separately by the evaluation script."""
import pytest

from app.ai import extractor, sheet_extractor
from app.ai.extractor import PageText, chunk_pages, extract_invoices, merge_across_chunks
from app.ai.normalize import normalize_invoice, parse_date, parse_number

PAGE_TEXT = """ACME SUPPLIES LTD
INVOICE  No: INV-2024-001     Date: 2024-03-15
Bill to: Globex Corporation
Widget  2 x 50.00  100.00
Subtotal 100.00
VAT 15.00
TOTAL USD 1,115.00"""

FIELDS = extractor.FIELDS


def llm_invoice(**kw):
    inv = {"page_start": 1, "page_end": 1, "invoice_number": "INV-2024-001",
           "invoice_date": "2024-03-15", "supplier_name": "Acme Supplies Ltd",
           "customer_name": "Globex Corporation", "subtotal": 100.0, "tax": 15.0, "total": 1115.0,
           "currency": "USD", "line_items": [{"description": "Widget", "quantity": 2,
                                              "unit_price": 50, "amount": 100}],
           "confidence": {f: 0.95 for f in FIELDS}}
    inv.update(kw)
    return inv


@pytest.fixture
def fake_llm(monkeypatch):
    calls = []

    def install(responses):
        it = iter(responses)

        def fake(prompt, schema, **_):
            calls.append(prompt)
            return next(it)
        monkeypatch.setattr(extractor, "generate_json", fake)
        monkeypatch.setattr(sheet_extractor, "generate_json", fake)
        return calls
    return install


def test_extracts_and_grounds_fields(fake_llm):
    fake_llm([{"invoices": [llm_invoice()]}])
    (inv,) = extract_invoices([PageText(1, PAGE_TEXT)])
    assert inv["invoice_number"] == "INV-2024-001"
    assert inv["total"] == 1115.0
    assert inv["ungrounded_fields"] == []


def test_hallucinated_value_is_caught(fake_llm):
    fake_llm([{"invoices": [llm_invoice(total=999.0, invoice_number="INV-9999")]}])
    (inv,) = extract_invoices([PageText(1, PAGE_TEXT)])
    assert set(inv["ungrounded_fields"]) == {"total", "invoice_number"}
    assert inv["confidence"]["total"] <= 0.3


def test_missing_values_stay_null(fake_llm):
    fake_llm([{"invoices": [llm_invoice(customer_name=None, tax=None)]}])
    (inv,) = extract_invoices([PageText(1, PAGE_TEXT)])
    assert inv["customer_name"] is None and inv["tax"] is None
    assert inv["confidence"]["tax"] == 0.0


def test_no_invoice_returns_empty(fake_llm):
    fake_llm([{"invoices": []}])
    assert extract_invoices([PageText(1, "Meeting notes, nothing billed.")]) == []


def test_blank_pages_skip_llm(fake_llm):
    calls = fake_llm([])
    assert extract_invoices([PageText(1, "   "), PageText(2, "")]) == []
    assert calls == []


def test_large_document_is_chunked():
    pages = [PageText(i, "x" * 5000) for i in range(1, 101)]
    chunks = chunk_pages(pages)
    assert len(chunks) > 1
    assert sum(len(c) for c in chunks) == 100
    assert all(sum(len(p.text) for p in c) <= extractor.MAX_CHUNK_CHARS for c in chunks)


def test_invoice_split_across_chunks_is_merged():
    a = llm_invoice(page_start=9, page_end=10, total=None, line_items=[{"description": "A"}])
    b = llm_invoice(page_start=11, page_end=11, supplier_name=None, line_items=[{"description": "B"}])
    other = llm_invoice(invoice_number="INV-2", page_start=12, page_end=12)
    merged = merge_across_chunks([[a], [b, other]])
    assert len(merged) == 2
    assert merged[0]["page_end"] == 11 and merged[0]["total"] == 1115.0
    assert [li["description"] for li in merged[0]["line_items"]] == ["A", "B"]


def test_page_numbers_clamped_to_chunk(fake_llm):
    fake_llm([{"invoices": [llm_invoice(page_start=50, page_end=80)]}])
    (inv,) = extract_invoices([PageText(3, PAGE_TEXT)])
    assert inv["page_start"] == inv["page_end"] == 3


@pytest.mark.parametrize("raw,expected", [
    ("1,250.00", 1250.0), ("1.250,00", 1250.0), ("$ 99", 99.0), ("(12.50)", -12.5),
    ("12,5", 12.5), ("1,250", 1250.0), ("abc", None), (None, None), (float("nan"), None)])
def test_parse_number(raw, expected):
    assert parse_number(raw) == expected


def test_parse_date_and_bad_date_flagged():
    assert parse_date("15 March 2024") == "2024-03-15"
    inv = normalize_invoice({"invoice_date": "sometime soon", "confidence": {"invoice_date": 0.9}})
    assert inv["invoice_date"] is None and inv["unparsed"]["invoice_date"] == "sometime soon"


# ---------- spreadsheets ----------

ROWS = [
    {"Invoice No": "INV-1", "Date": "2024-01-05", "Vendor": "Acme", "Item": "A", "Qty": 1, "Amount": 10, "Total": 30},
    {"Invoice No": "INV-1", "Date": "2024-01-05", "Vendor": "Acme", "Item": "B", "Qty": 2, "Amount": 20, "Total": 30},
    {"Invoice No": "INV-2", "Date": "2024-01-06", "Vendor": "Initech", "Item": "C", "Qty": 1, "Amount": "1,000.50", "Total": "1,000.50"},
]


def test_sheet_heuristic_mapping_groups_rows(fake_llm):
    calls = fake_llm([])
    invs = sheet_extractor.extract_from_table(list(ROWS[0]), ROWS, sheet_no=1)
    assert calls == []  # obvious headers: no LLM call needed
    assert [i["invoice_number"] for i in invs] == ["INV-1", "INV-2"]
    assert len(invs[0]["line_items"]) == 2
    assert invs[1]["total"] == 1000.5 and invs[0]["supplier_name"] == "Acme"


def test_sheet_unusual_headers_use_llm(fake_llm):
    rows = [{"Ref": "X-1", "Payee": "Acme", "Gross": 50}]
    mapping = {f: None for f in sheet_extractor.ALL}
    mapping.update(invoice_number="Ref", supplier_name="Payee", total="Gross")
    calls = fake_llm([{"contains_invoice_data": True, "mapping": mapping}])
    (inv,) = sheet_extractor.extract_from_table(["Ref", "Payee", "Gross"], rows, 1)
    assert len(calls) == 1 and "Ref" in calls[0]
    assert inv["invoice_number"] == "X-1" and inv["total"] == 50.0


def test_sheet_llm_hallucinated_column_ignored(fake_llm):
    mapping = {f: None for f in sheet_extractor.ALL}
    mapping.update(invoice_number="Ref", total="NoSuchColumn")
    fake_llm([{"contains_invoice_data": True, "mapping": mapping}])
    (inv,) = sheet_extractor.extract_from_table(["Ref"], [{"Ref": "X-1"}], 1)
    assert inv["total"] is None


def test_non_invoice_sheet(fake_llm):
    fake_llm([{"contains_invoice_data": False, "mapping": {}}])
    assert sheet_extractor.extract_from_table(["Name", "Age"], [{"Name": "a", "Age": 3}], 1) == []
