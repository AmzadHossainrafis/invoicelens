"""Duplicates and PDF↔PDF / PDF↔Excel cross-verification (needs Postgres)."""
from app.models import Document
from app.tasks import save_invoices


def inv(**kw):
    base = {"invoice_number": "INV-100", "invoice_date": "2024-03-15", "supplier_name": "Acme Ltd",
            "customer_name": "Globex", "subtotal": 100.0, "tax": 15.0, "total": 115.0,
            "currency": "USD", "confidence": {}, "ungrounded_fields": [], "line_items": [],
            "page_start": 1, "page_end": 1, "source": "llm"}
    base.update(kw)
    return base


def doc(s, name, ftype="pdf"):
    d = Document(filename=name, stored_path="/x", file_type=ftype, size_bytes=1, sha256=name,
                 status="completed")
    s.add(d)
    s.flush()
    return d


def issue_codes(invoice):
    return {i.code for i in invoice.issues}


def test_pdf_vs_excel_match_is_verified(db_session):
    s = db_session
    (a,) = save_invoices(s, doc(s, "a.pdf"), [inv()])
    (b,) = save_invoices(s, doc(s, "ledger.xlsx", "xlsx"), [inv(invoice_number="inv 100", source="spreadsheet")])
    s.commit()
    s.refresh(a); s.refresh(b)
    assert issue_codes(a) == {"CROSS_VERIFIED"} and not a.needs_review
    assert "PDF↔Excel verified" in b.issues[0].message


def test_pdf_vs_excel_mismatch_needs_review(db_session):
    s = db_session
    (a,) = save_invoices(s, doc(s, "a.pdf"), [inv()])
    save_invoices(s, doc(s, "ledger.xlsx", "xlsx"), [inv(subtotal=110.0, total=125.0)])
    s.commit()
    s.refresh(a)
    (issue,) = a.issues
    assert issue.code == "CROSS_MISMATCH" and a.needs_review
    assert "total 115.00 here, 125.00 there" in issue.message


def test_same_invoice_in_two_pdfs_is_duplicate(db_session):
    s = db_session
    d1 = doc(s, "a.pdf")
    save_invoices(s, d1, [inv()])
    (b,) = save_invoices(s, doc(s, "b.pdf"), [inv()])
    s.commit()
    s.refresh(b); s.refresh(d1)
    assert issue_codes(b) == {"DUPLICATE_INVOICE"} and b.needs_review
    assert d1.status == "needs_review"  # the earlier document is re-flagged too


def test_duplicate_inside_one_file(db_session):
    s = db_session
    a, b = save_invoices(s, doc(s, "a.pdf"), [inv(), inv(page_start=2, page_end=2)])
    s.commit()
    s.refresh(a); s.refresh(b)
    assert "same file" in a.issues[0].message
    # one issue per side: the pair used to be compared from both sides and recorded twice
    assert [i.code for i in a.issues] == ["DUPLICATE_INVOICE"]
    assert [i.code for i in b.issues] == ["DUPLICATE_INVOICE"]


def test_three_copies_inside_one_file(db_session):
    s = db_session
    saved = save_invoices(s, doc(s, "a.pdf"), [inv(page_start=n, page_end=n) for n in (1, 2, 3)])
    s.commit()
    for i in saved:
        s.refresh(i)
        assert len(i.issues) == 2  # one per other copy


def test_different_supplier_same_number_is_not_matched(db_session):
    s = db_session
    save_invoices(s, doc(s, "a.pdf"), [inv()])
    (b,) = save_invoices(s, doc(s, "b.pdf"), [inv(supplier_name="Totally Other Corp", total=999)])
    s.commit()
    s.refresh(b)
    assert not {"DUPLICATE_INVOICE", "CROSS_MISMATCH"} & issue_codes(b)


def test_reprocessing_clears_stale_cross_issues(db_session):
    s = db_session
    d1 = doc(s, "a.pdf")
    (a,) = save_invoices(s, d1, [inv()])
    (b,) = save_invoices(s, doc(s, "b.pdf"), [inv()])
    s.commit()
    save_invoices(s, d1, [inv(invoice_number="INV-NEW")])  # a.pdf re-extracted differently
    s.commit()
    s.refresh(b)
    assert b.issues == [] and not b.needs_review


def test_small_difference_on_large_amount_is_a_mismatch(db_session):
    s = db_session
    (a,) = save_invoices(s, doc(s, "a.pdf"), [inv(subtotal=50170.53, tax=7526.58, total=57697.11)])
    save_invoices(s, doc(s, "ledger.xlsx", "xlsx"), [inv(subtotal=50170.53, tax=7526.58, total=57712.11)])
    s.commit()
    s.refresh(a)
    assert {i.code for i in a.issues} == {"CROSS_MISMATCH"}
