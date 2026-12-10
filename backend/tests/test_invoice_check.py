"""The invoice check: documents that are clearly not invoices are stopped before extraction, and
everything else (real invoices, unclear answers, a failing model) continues as usual."""
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import tasks
from app.ai import classifier, extractor, sheet_extractor
from app.ai.classifier import OTHER_TYPES, SCHEMA, check_invoice, message, pick_pages
from app.ai.llm import LLMError, QuotaExhausted
from app.config import settings
from app.models import Document, DocumentPage
from tests.test_api import KEY, client, invoice_text, make_pdf, upload  # noqa: F401

PO_TEXT = "PURCHASE ORDER PO-7781\nTo: Acme Ltd\nPlease supply 20 office chairs at 45.00 each.\nDeliver by 1 May 2024"


def answer(document_type, contains_invoice, confidence):
    return {"document_type": document_type, "contains_invoice": contains_invoice, "confidence": confidence}


NO = answer("purchase_order", False, 0.97)
YES = answer("invoice", True, 0.97)


@pytest.fixture
def model(monkeypatch):
    """Set the model's answers, one per call (the last one repeats); returns the prompts it got."""
    prompts = []

    def install(*answers):
        left = list(answers)

        def fake(prompt, schema, **kw):
            prompts.append(prompt)
            a = left.pop(0) if len(left) > 1 else left[0]
            if isinstance(a, Exception):
                raise a
            return a
        monkeypatch.setattr(classifier, "generate_json", fake)
        return prompts
    return install


@pytest.fixture
def no_extraction(monkeypatch):
    """Count extraction calls, to prove a stopped document never reaches them."""
    calls = []
    monkeypatch.setattr(extractor, "generate_json", lambda p, s, **k: calls.append(p) or {"invoices": []})
    return calls


def page(n, text="", method="text", conf=None):
    return SimpleNamespace(page_no=n, text=text, method=method, ocr_confidence=conf)


def detail(client, doc_id):
    return client.get(f"/documents/{doc_id}", headers=KEY).json()


# ---------- when a document is stopped ----------

@pytest.mark.parametrize("reply,stops", [
    (NO, True),
    (YES, False),
    (answer("purchase_order", False, 0.89), False),  # not sure enough
    (answer("purchase_order", True, 0.99), False),   # an invoice is in there somewhere
    (answer("invoice", False, 0.99), False),         # contradicts itself
    (answer("unclear", False, 0.99), False),         # unreadable
    (answer("a new type", False, 0.99), False),      # not a type we know
    (answer("proforma_invoice", True, 0.99), False),
    ({"document_type": None, "contains_invoice": None, "confidence": None}, False),
])
def test_only_a_confident_clear_no_stops(model, reply, stops):
    model(reply)
    assert check_invoice([page(1, PO_TEXT)], render=None).stops is stops


def test_threshold_is_configurable(model, monkeypatch):
    monkeypatch.setattr(settings, "invoice_check_confidence", 0.99)
    model(NO)
    assert not check_invoice([page(1, PO_TEXT)], render=None).stops


def test_every_type_the_model_can_name_has_a_message():
    for t in SCHEMA["properties"]["document_type"]["enum"]:
        if t in OTHER_TYPES:
            assert message(t).startswith("Not an invoice. This ")
    assert "invoice" not in OTHER_TYPES and "unclear" not in OTHER_TYPES


# ---------- scans: a "no" must hold for the page images too ----------

def test_scan_is_not_stopped_when_its_image_shows_an_invoice(model):
    prompts = model(NO, YES)  # garbled OCR text says no, the image says yes
    r = check_invoice([page(1, PO_TEXT, "ocr", 0.5)], render=lambda n, w: b"jpeg")
    assert not r.stops and len(prompts) == 2 and not isinstance(prompts[1], str)


def test_scan_is_stopped_when_text_and_image_agree(model):
    prompts = model(NO, NO)
    assert check_invoice([page(1, PO_TEXT, "ocr", 0.99)], render=lambda n, w: b"jpeg").stops
    assert len(prompts) == 2


def test_image_is_not_sent_when_the_text_is_an_invoice(model):
    prompts = model(YES)
    assert not check_invoice([page(1, "INVOICE 1", "ocr", 0.99)], render=None).stops
    assert len(prompts) == 1


def test_scan_without_any_text_is_judged_by_its_image(model):
    prompts = model(answer("picture", False, 0.99))
    assert check_invoice([page(1, "", "ocr", None)], render=lambda n, w: b"jpeg").stops
    assert len(prompts) == 1 and not isinstance(prompts[0], str)


@pytest.mark.parametrize("ocr_confidence,stops", [(0.98, True), (0.5, False)])
def test_vision_off_never_sends_images(model, monkeypatch, ocr_confidence, stops):
    monkeypatch.setattr(settings, "vision_mode", "off")
    model(NO)

    def render(n, w):
        raise AssertionError("page image rendered although vision is off")
    r = check_invoice([page(1, PO_TEXT, "ocr", ocr_confidence)], render)
    assert bool(r and r.stops) is stops  # only clearly read text is trusted without the image


# ---------- which pages the model sees ----------

def test_an_invoice_deep_inside_a_long_document_is_shown_to_the_model(model):
    prompts = model(YES)
    pages = [page(n, f"Chapter {n}. Notes from the meeting.") for n in range(1, 201)]
    pages[149].text = invoice_text("DEEP-1")
    check_invoice(pages, render=None)
    assert "DEEP-1" in prompts[0] and "=== PAGE 1 ===" in prompts[0] and "5 of the document's 200" in prompts[0]


def test_pick_pages_keeps_order_and_limit():
    pages = [page(n, "invoice total due" if n in (7, 9) else "text") for n in range(1, 11)]
    assert [p.page_no for p in pick_pages(pages, 3)] == [1, 7, 9]
    assert len(pick_pages(pages[:2], 3)) == 2


def test_long_page_keeps_its_start_and_end(model):
    prompts = model(YES)
    check_invoice([page(1, "TITLE-TOP " + "x" * 20_000 + " TOTAL-END")], render=None)
    assert "TITLE-TOP" in prompts[0] and "TOTAL-END" in prompts[0] and len(prompts[0]) < 8000


def test_braces_in_a_document_do_not_break_the_prompt(model):
    prompts = model(YES)
    check_invoice([page(1, 'contract {party} {"a": 1} {}')], render=None)
    assert "{party}" in prompts[0]


# ---------- the whole pipeline ----------

def test_purchase_order_is_stopped_and_the_user_is_told(client, tmp_path, model, no_extraction, db_session):
    model(NO)
    (doc,) = upload(client, make_pdf(tmp_path / "po.pdf", PO_TEXT))
    d = detail(client, doc["id"])
    assert d["status"] == "not_invoice" and d["document_type"] == "purchase_order"
    assert d["error"] == message("purchase_order")
    assert d["invoices"] == [] and no_extraction == []  # no extraction was paid for
    assert {"invoice_check"} <= {e["event"] for e in d["events"]}
    # listed under its own status, not as something to review or retry
    r = client.get("/documents", params={"status": "not_invoice"}, headers=KEY).json()
    assert [x["id"] for x in r["documents"]] == [doc["id"]]
    s = client.get("/stats", headers=KEY).json()
    assert s["documents_by_status"] == {"not_invoice": 1}
    assert s["invoices_needing_review"] == 0 and s["failed_you_can_retry"] == 0
    # not searchable, and nothing for the maintenance loop to embed
    for mode in ("keyword", "semantic", "hybrid"):
        assert client.get("/search", params={"q": "office chairs", "mode": mode}, headers=KEY).json()["results"] == []
    assert db_session.scalars(select(DocumentPage.embedding)).all() == [None]


def test_invoice_passes_and_records_its_type(client, tmp_path, model):
    model(YES)
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    d = detail(client, doc["id"])
    assert d["status"] == "completed" and d["document_type"] == "invoice" and d["error"] is None
    assert client.get("/search", params={"q": "bolts", "mode": "keyword"}, headers=KEY).json()["results"]


def test_unsure_document_goes_through_extraction_as_before(client, tmp_path, model, no_extraction):
    model(answer("letter", False, 0.6))
    (doc,) = upload(client, make_pdf(tmp_path / "l.pdf", "Dear team, thank you for your order of twelve chairs."))
    d = detail(client, doc["id"])
    assert len(no_extraction) == 1
    assert d["status"] == "needs_review" and d["error"] == "No invoice or receipt found in this document"


@pytest.mark.parametrize("error", [LLMError("down"), QuotaExhausted("quota"), ValueError("bad answer")])
def test_a_failing_check_never_loses_a_document(client, tmp_path, model, error):
    model(error)
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    assert detail(client, doc["id"])["status"] == "completed"


def test_check_can_be_switched_off(client, tmp_path, model, monkeypatch):
    monkeypatch.setattr(settings, "invoice_check", False)
    prompts = model(NO)
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    assert detail(client, doc["id"])["status"] == "completed" and prompts == []


@pytest.mark.parametrize("bad", [{"label": "REPAIRED", "method": "text"}, {"label": None, "method": "error"}])
def test_damaged_document_is_never_stopped(model, bad):
    prompts = model(NO)
    pages = [DocumentPage(page_no=1, text=PO_TEXT, method="text"), DocumentPage(page_no=2, text="", **bad)]
    assert tasks._check_invoice(Document(stored_path="/x", file_type="pdf"), pages) is None and prompts == []


def test_reprocessing_a_stopped_document_checks_it_again(client, tmp_path, model):
    model(NO, YES)
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    assert detail(client, doc["id"])["status"] == "not_invoice"
    assert client.post(f"/documents/{doc['id']}/reprocess", headers=KEY).status_code == 202
    d = detail(client, doc["id"])
    assert d["status"] == "completed" and d["error"] is None and d["document_type"] == "invoice"


def test_stopping_on_reprocess_removes_the_old_invoices(client, tmp_path, model):
    model(YES, NO)
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    assert len(detail(client, doc["id"])["invoices"]) == 1
    client.post(f"/documents/{doc['id']}/reprocess", headers=KEY)
    d = detail(client, doc["id"])
    assert d["status"] == "not_invoice" and d["invoices"] == []


# ---------- spreadsheets ----------

NOT_MAPPED = {"contains_invoice_data": False, "mapping": {f: None for f in sheet_extractor.ALL}}


def test_spreadsheet_without_invoice_data_is_stopped(client, tmp_path, model, monkeypatch):
    monkeypatch.setattr(sheet_extractor, "generate_json", lambda p, s, **k: NOT_MAPPED)
    model(answer("other", False, 0.98))
    (tmp_path / "staff.csv").write_text("Name,Phone,Birthday\nAda,555-1,1990-01-02\nBob,555-2,1991-02-03\n")
    (doc,) = upload(client, tmp_path / "staff.csv")
    d = detail(client, doc["id"])
    assert d["status"] == "not_invoice" and d["document_type"] == "spreadsheet"
    assert d["error"] == "Not an invoice. This spreadsheet doesn't contain invoice data."


def test_invoice_laid_out_as_a_form_in_a_spreadsheet_is_not_called_something_else(client, tmp_path, model, monkeypatch):
    monkeypatch.setattr(sheet_extractor, "generate_json", lambda p, s, **k: NOT_MAPPED)  # no column fits
    model(YES)
    (tmp_path / "form.csv").write_text("ACME LTD,,\nTAX DOC,No 7,\nWidgets,2,50.00\nTo pay,,100.00\n")
    (doc,) = upload(client, tmp_path / "form.csv")
    assert detail(client, doc["id"])["status"] == "needs_review"


def test_ledger_spreadsheet_skips_the_check(client, tmp_path, model):
    prompts = model(NO)
    (tmp_path / "l.csv").write_text("Invoice No,Vendor,Total,Currency\nL-1,Acme,100,USD\n")
    (doc,) = upload(client, tmp_path / "l.csv")
    assert len(detail(client, doc["id"])["invoices"]) == 1 and prompts == []
