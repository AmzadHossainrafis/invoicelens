"""API tests: the whole pipeline runs synchronously with Gemini replaced by deterministic fakes."""
import hashlib
import math
import re
from pathlib import Path

import fitz
import pytest
from fastapi.testclient import TestClient

from app import tasks
from app.ai import extractor
from app.api import documents as documents_api
from app.api import invoices as invoices_api
from app.api import search as search_api
from app.config import settings
from app.main import app

# The API key, plus (while the client fixture is active) a signed-in user's session. Tests pass
# headers=KEY on every call, so every request below is made as that user, in their workspace.
KEY = {"X-API-Key": settings.api_key}
API_KEY_ONLY = {"X-API-Key": settings.api_key}
_n = iter(range(10**9))


def signup(client, email=None, name=None) -> dict:
    """Create an account; returns the headers to act as that user."""
    email = email or f"user{next(_n)}@example.test"
    r = client.post("/auth/signup", json={"email": email, "password": "correct horse battery", "name": name},
                    headers=API_KEY_ONLY)
    assert r.status_code == 201, r.text
    return {**API_KEY_ONLY, "Authorization": f"Bearer {r.json()['token']}"}


# ---------- fakes ----------

def fake_generate_json(prompt, schema, **_):
    """Reads our simple test invoices with regexes, like a (perfect) LLM would."""
    if not isinstance(prompt, str):  # vision request (image parts): nothing to read in test images
        return {"invoices": []}
    invoices = []
    for page_no, body in re.findall(r"=== PAGE (\d+) ===\n(.*?)(?=\n\n=== PAGE|\Z)", prompt, re.S):
        m = lambda p: (re.search(p, body) or [None, None])[1]  # noqa: E731
        num = m(r"INVOICE #(\S+)")
        if not num:
            continue
        amt = lambda p: float(m(p).replace(",", "")) if m(p) else None  # noqa: E731
        invoices.append({
            "page_start": int(page_no), "page_end": int(page_no), "invoice_number": num,
            "invoice_date": m(r"Date: (\S+)"), "supplier_name": body.splitlines()[0].strip(),
            "customer_name": m(r"Bill To: (.+)"), "subtotal": amt(r"Subtotal ([\d,.]+)"),
            "tax": amt(r"Tax ([\d,.]+)"), "total": amt(r"Total USD ([\d,.]+)"), "currency": "USD",
            "line_items": [{"description": d, "quantity": float(q), "unit_price": float(p), "amount": float(a)}
                           for d, q, p, a in re.findall(r"Item (.+?) (\d+) x ([\d.]+) = ([\d.]+)", body)],
            "confidence": {f: 0.95 for f in extractor.FIELDS}})
    return {"invoices": invoices}


def fake_embed(texts, task="RETRIEVAL_DOCUMENT"):
    """Bag-of-words hashing: texts sharing words are 'similar'."""
    out = []
    for t in texts:
        v = [0.0] * 768
        for w in re.findall(r"[a-z]{3,}", t.lower()):
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 768] += 1
        n = math.sqrt(sum(x * x for x in v)) or 1
        out.append([x / n for x in v])
    return out


def invoice_text(num, supplier="ACME LTD", total=110.0, item="Steel bolts", date="2024-03-15"):
    return (f"{supplier}\nINVOICE #{num}\nDate: {date}\nBill To: Globex Corp\n"
            f"Item {item} 2 x 50.00 = 100.00\nSubtotal 100.00\nTax 10.00\nTotal USD {total:,.2f}")


def make_pdf(path, *pages):
    doc = fitz.open()
    for text in pages:
        doc.new_page().insert_text((50, 60), text, fontsize=10)
    doc.save(path)
    return path


@pytest.fixture
def client(db_session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(extractor, "generate_json", fake_generate_json)
    monkeypatch.setattr(tasks, "embed_texts", fake_embed)
    monkeypatch.setattr(invoices_api, "embed_texts", fake_embed)
    monkeypatch.setattr(search_api, "embed_query", lambda q: fake_embed([q])[0])
    monkeypatch.setattr(documents_api, "enqueue_document",
                        lambda doc_id, job_id=None: tasks.process_document(doc_id))  # run inline
    with TestClient(app) as c:
        KEY.update(signup(c, "owner@example.test", "Olivia"))
        yield c
    KEY.pop("Authorization", None)


def upload(client, *paths):
    files = [("files", (p.name, p.read_bytes())) for p in paths]
    r = client.post("/documents", files=files, headers=KEY)
    assert r.status_code == 202, r.text
    return r.json()["documents"]


def first_invoice(client, doc_id):
    return client.get(f"/documents/{doc_id}", headers=KEY).json()["invoices"][0]


# ---------- auth & input ----------

@pytest.mark.parametrize("method,path", [
    ("get", "/documents"), ("get", "/documents/x"), ("post", "/documents/x/reprocess"),
    ("get", "/invoices"), ("get", "/invoices/x"), ("patch", "/invoices/x"),
    ("get", "/search?q=a"), ("get", "/stats"), ("get", "/documents/x/file")])
def test_every_endpoint_requires_api_key(client, method, path):
    assert getattr(client, method)(path).status_code == 401
    assert getattr(client, method)(path, headers={"X-API-Key": "wrong"}).status_code == 401


def test_health_is_public(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_upload_mixed_batch(client, tmp_path):
    good = make_pdf(tmp_path / "a.pdf", invoice_text("A-1"))
    (tmp_path / "x.exe").write_bytes(b"MZ")
    (tmp_path / "fake.pdf").write_bytes(b"hello")
    docs = upload(client, good, tmp_path / "x.exe", tmp_path / "fake.pdf")
    assert docs[0]["status"] == "queued" and "id" in docs[0]
    assert "error" in docs[1] and "error" in docs[2]
    d = client.get(f"/documents/{docs[0]['id']}", headers=KEY).json()
    assert d["status"] == "completed"
    assert d["invoices"][0]["invoice_number"] == "A-1"
    assert [e["event"] for e in d["events"]][:2] == ["uploaded", "status_change"]


def test_upload_size_limit(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_mb", 0)
    r = client.post("/documents", files=[("files", ("a.pdf", b"%PDF-1.4 data"))], headers=KEY)
    assert r.status_code == 413


def test_download_original(client, tmp_path):
    p = make_pdf(tmp_path / "a.pdf", invoice_text("A-1"))
    (doc,) = upload(client, p)
    r = client.get(f"/documents/{doc['id']}/file", headers=KEY)
    assert r.status_code == 200 and r.content == p.read_bytes()
    assert r.headers["content-type"] == "application/pdf"
    assert client.get("/documents/nope/file", headers=KEY).status_code == 404


def test_page_image_rendering(client, tmp_path):
    from PIL import Image
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1"), invoice_text("A-2")))
    r = client.get(f"/documents/{doc['id']}/pages/2/image", params={"width": 400}, headers=KEY)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.content[:4] == b"\x89PNG"
    assert client.get(f"/documents/{doc['id']}/pages/3/image", headers=KEY).status_code == 404

    from PIL import ImageDraw, ImageFont
    tiff = tmp_path / "scan.tiff"
    frames = [Image.new("RGB", (800, 600), c) for c in ("white", "lightgray")]
    for f in frames:  # blank frames are refused at upload, so each page carries some writing
        ImageDraw.Draw(f).text((40, 40), "INVOICE #T-1\nTotal 10.00", fill="black",
                               font=ImageFont.load_default(size=40))
    frames[0].save(tiff, save_all=True, append_images=frames[1:])
    (tdoc,) = upload(client, tiff)  # TIFF: browsers can't show it, so we render PNG
    r = client.get(f"/documents/{tdoc['id']}/pages/2/image", params={"width": 400}, headers=KEY)
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG"


# ---------- listing & filters ----------

def test_invoice_filters_and_sorting(client, tmp_path):
    upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1"),
                            invoice_text("A-2", supplier="BETA TRADING", total=999.0)))
    get = lambda **p: client.get("/invoices", params=p, headers=KEY).json()  # noqa: E731
    assert get()["total"] == 2
    assert [i["invoice_number"] for i in get(needs_review=True)["invoices"]] == ["A-2"]
    assert [i["invoice_number"] for i in get(q="beta")["invoices"]] == ["A-2"]
    assert [i["invoice_number"] for i in get(issue_code="TOTAL_MISMATCH")["invoices"]] == ["A-2"]
    assert [i["invoice_number"] for i in get(max_total=500)["invoices"]] == ["A-1"]
    assert [i["invoice_number"] for i in get(sort="-total")["invoices"]] == ["A-2", "A-1"]
    assert get(date_from="2024-03-16")["total"] == 0
    assert get(q="100%")["total"] == 0  # wildcards are escaped
    assert client.get("/invoices", params={"sort": "evil"}, headers=KEY).status_code == 422


def test_document_list_and_stats(client, tmp_path):
    upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    docs = client.get("/documents", params={"status": "completed"}, headers=KEY).json()
    assert docs["total"] == 1 and docs["documents"][0]["invoice_count"] == 1
    s = client.get("/stats", headers=KEY).json()
    assert s["documents"] == 1 and s["invoices"] == 1 and s["invoices_needing_review"] == 0


# ---------- manual corrections ----------

def test_correction_fixes_issue_and_records_history(client, tmp_path):
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1", total=999.0)))
    inv = first_invoice(client, doc["id"])
    assert inv["needs_review"] and "TOTAL_MISMATCH" in {i["code"] for i in inv["issues"]}

    r = client.patch(f"/invoices/{inv['id']}", json={"total": 110.0, "note": "typo on scan"}, headers=KEY)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["changes"] == {"total": [999.0, 110.0]}
    assert not out["needs_review"] and out["corrected"] and out["issues"] == []
    assert out["confidence"]["total"] == 1.0

    detail = client.get(f"/invoices/{inv['id']}", headers=KEY).json()
    assert detail["history"][0]["detail"]["changes"]["total"] == [999.0, 110.0]
    assert client.get(f"/documents/{doc['id']}", headers=KEY).json()["status"] == "completed"


def test_correction_can_introduce_issue(client, tmp_path):
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    inv = first_invoice(client, doc["id"])
    out = client.patch(f"/invoices/{inv['id']}", json={"supplier_name": None}, headers=KEY).json()
    assert out["needs_review"] and "MISSING_FIELD" in {i["code"] for i in out["issues"]}


def test_correct_line_items(client, tmp_path):
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    inv = first_invoice(client, doc["id"])
    out = client.patch(f"/invoices/{inv['id']}", headers=KEY, json={"line_items": [
        {"description": "Bolts", "quantity": 1, "unit_price": 60, "amount": 60},
        {"description": "Nuts", "quantity": 1, "unit_price": 40, "amount": 40}]}).json()
    assert len(out["line_items"]) == 2 and not out["needs_review"]


@pytest.mark.parametrize("body", [{"invoice_date": "15/03/2024"}, {"currency": "dollars"},
                                  {"total": "abc"}, {"hacker_field": 1}])
def test_invalid_corrections_rejected(client, tmp_path, body):
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    inv = first_invoice(client, doc["id"])
    assert client.patch(f"/invoices/{inv['id']}", json=body, headers=KEY).status_code == 422


def test_approve_and_unapprove(client, tmp_path):
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1", total=999.0)))
    inv = first_invoice(client, doc["id"])
    out = client.patch(f"/invoices/{inv['id']}", json={"approved": True}, headers=KEY).json()
    assert out["approved"] and not out["needs_review"] and out["issues"]  # issues stay visible
    assert client.get(f"/documents/{doc['id']}", headers=KEY).json()["status"] == "completed"
    out = client.patch(f"/invoices/{inv['id']}", json={"approved": False}, headers=KEY).json()
    assert out["needs_review"]


def test_approving_a_duplicate_sticks(client, tmp_path):
    upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    (d2,) = upload(client, make_pdf(tmp_path / "b.pdf", invoice_text("A-1") + "\n(copy)"))
    inv = first_invoice(client, d2["id"])
    assert "DUPLICATE_INVOICE" in {i["code"] for i in inv["issues"]}
    out = client.patch(f"/invoices/{inv['id']}", json={"approved": True}, headers=KEY).json()
    assert out["approved"] and not out["needs_review"]


def test_correction_resolves_cross_mismatch_on_other_document(client, tmp_path):
    (d1,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    csv = tmp_path / "ledger.csv"
    csv.write_text("Invoice No,Supplier,Customer,Date,Subtotal,Tax,Total,Currency\n"
                   "A-1,ACME LTD,Globex Corp,2024-03-15,100,10,120,USD\n")
    (d2,) = upload(client, csv)
    pdf_inv = first_invoice(client, d1["id"])
    assert "CROSS_MISMATCH" in {i["code"] for i in pdf_inv["issues"]}

    ledger_inv = first_invoice(client, d2["id"])  # ledger had the typo: 120 instead of 110
    client.patch(f"/invoices/{ledger_inv['id']}", json={"total": 110.0, "subtotal": 100.0}, headers=KEY)
    pdf_inv = first_invoice(client, d1["id"])
    assert {i["code"] for i in pdf_inv["issues"]} == {"CROSS_VERIFIED"} and not pdf_inv["needs_review"]
    assert client.get(f"/documents/{d1['id']}", headers=KEY).json()["status"] == "completed"


def test_unknown_invoice_404(client):
    assert client.patch("/invoices/nope", json={"total": 1}, headers=KEY).status_code == 404


# ---------- search ----------

@pytest.fixture
def indexed(client, tmp_path):
    upload(client, make_pdf(tmp_path / "hardware.pdf", invoice_text("H-1", item="Steel bolts")),
           make_pdf(tmp_path / "office.pdf", invoice_text("O-1", supplier="PAPER WORLD", item="Printer paper")))
    return client


def test_keyword_search_finds_pages_and_invoices(indexed):
    r = indexed.get("/search", params={"q": "printer", "mode": "keyword"}, headers=KEY).json()
    assert {h["filename"] for h in r["results"]} == {"office.pdf"}
    assert {h["type"] for h in r["results"]} == {"invoice", "page"}
    page = next(h for h in r["results"] if h["type"] == "page")
    assert "«" in page["snippet"]  # highlighted match


def test_semantic_search_ranks_relevant_first(indexed):
    r = indexed.get("/search", params={"q": "steel bolts supplier", "mode": "semantic"}, headers=KEY).json()
    assert r["results"][0]["filename"] == "hardware.pdf"
    assert r["results"][0]["score"] > r["results"][-1]["score"]


def test_hybrid_search(indexed):
    r = indexed.get("/search", params={"q": "paper"}, headers=KEY).json()
    assert r["mode"] == "hybrid" and r["results"][0]["filename"] == "office.pdf"


def test_one_big_document_cannot_flood_results(client, tmp_path):
    pages = [invoice_text(f"B-{i}", item="Copper wire") for i in range(15)]
    upload(client, make_pdf(tmp_path / "big.pdf", *pages),
           make_pdf(tmp_path / "small.pdf", invoice_text("S-1", item="Copper pipe")))
    for mode in ("keyword", "semantic"):
        r = client.get("/search", params={"q": "copper", "mode": mode, "limit": 50}, headers=KEY).json()
        page_hits = [h for h in r["results"] if h["type"] == "page"]
        assert sorted(h["filename"] for h in page_hits) == ["big.pdf", "small.pdf"], mode
        big = next(h for h in page_hits if h["filename"] == "big.pdf")
        assert big["other_matching_pages"] == 14


def test_semantic_failure_falls_back(indexed, monkeypatch):
    def boom(q):
        raise RuntimeError("quota")
    monkeypatch.setattr(search_api, "embed_query", boom)
    r = indexed.get("/search", params={"q": "paper"}, headers=KEY).json()
    assert r["warning"] and r["results"]
    assert indexed.get("/search", params={"q": "paper", "mode": "semantic"}, headers=KEY).status_code == 503


# ---------- failures & reprocessing ----------

def test_embedding_failure_does_not_fail_document(client, tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("embedding quota exceeded")
    monkeypatch.setattr(tasks, "embed_texts", boom)
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    d = client.get(f"/documents/{doc['id']}", headers=KEY).json()
    assert d["status"] == "completed"
    assert "embedding_failed" in [e["event"] for e in d["events"]]
    assert "quota" not in str(d)  # error details stay in the server log


def test_llm_outage_marks_failed_and_reprocess_recovers(client, tmp_path, monkeypatch):
    def outage(*a, **k):
        raise extractor_llm_error("Gemini API error 503")
    from app.ai.llm import LLMError as extractor_llm_error
    monkeypatch.setattr(extractor, "generate_json", outage)
    monkeypatch.setattr(documents_api, "enqueue_document", lambda doc_id, job_id=None: None)  # queue only
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    with pytest.raises(extractor_llm_error):
        tasks.process_document(doc["id"])  # RQ would retry this
    d = client.get(f"/documents/{doc['id']}", headers=KEY).json()
    assert d["status"] == "failed" and d["error"] == "Processing failed"
    assert "503" not in str(d) and "Gemini" not in str(d) and "LLM" not in str(d)  # no details leak

    monkeypatch.setattr(extractor, "generate_json", fake_generate_json)  # Gemini is back
    r = client.post("/documents/reprocess-failed", headers=KEY)
    assert r.json()["requeued"] == [doc["id"]]
    tasks.process_document(doc["id"])
    d = client.get(f"/documents/{doc['id']}", headers=KEY).json()
    assert d["status"] == "completed" and d["attempts"] == 2 and len(d["invoices"]) == 1


def test_reprocess_running_document_conflicts(client, tmp_path, monkeypatch):
    from app.jobs import DocumentLock
    monkeypatch.setattr(documents_api, "enqueue_document", lambda doc_id, job_id=None: None)
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    held = DocumentLock(doc["id"])
    assert held.acquire()  # a worker is processing it
    try:
        assert client.post(f"/documents/{doc['id']}/reprocess", headers=KEY).status_code == 409
    finally:
        held.release()


def test_reprocess_stuck_document_is_allowed(client, tmp_path, monkeypatch):
    """Status says 'processing' but no worker holds it (the worker crashed)."""
    from app.db import SessionLocal
    from app.models import Document
    calls = []
    monkeypatch.setattr(documents_api, "enqueue_document", lambda doc_id, job_id=None: calls.append(job_id))
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    with SessionLocal() as s:
        s.get(Document, doc["id"]).status = "processing"
        s.commit()
    r = client.post(f"/documents/{doc['id']}/reprocess", headers=KEY)
    assert r.status_code == 202 and len(calls) == 2 and calls[0] != calls[1]


@pytest.mark.parametrize("body", ['{"total": NaN}', '{"total": Infinity}', '{"total": -Infinity}',
                                  '{"total": 1e400}', '{"subtotal": 1e13}',
                                  '{"line_items": [{"amount": NaN}]}'])
def test_patch_rejects_non_finite_and_huge_amounts(client, tmp_path, body):
    """These used to pass validation and then fail with a 500 when stored or serialized."""
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    inv = first_invoice(client, doc["id"])
    r = client.patch(f"/invoices/{inv['id']}", content=body,
                     headers={**KEY, "Content-Type": "application/json"})
    assert r.status_code == 422, r.text
    assert client.get(f"/invoices/{inv['id']}", headers=KEY).json()["total"] == 110.0


def test_failure_with_retry_left_stays_queued_and_blocks_reprocess(client, tmp_path, monkeypatch):
    """While RQ's retry of a failed run is pending, the document is still waiting, not failed:
    Reprocess must not start a second run next to the retry."""
    from datetime import timedelta
    from types import SimpleNamespace
    from app.ai.llm import LLMError
    from app.jobs import get_queue

    def outage(*a, **k):
        raise LLMError("Gemini API error 503")
    monkeypatch.setattr(extractor, "generate_json", outage)
    monkeypatch.setattr(documents_api, "enqueue_document", lambda doc_id, job_id=None: None)
    monkeypatch.setattr(tasks, "get_current_job", lambda: SimpleNamespace(should_retry=True))
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    with pytest.raises(LLMError):
        tasks.process_document(doc["id"])
    d = client.get(f"/documents/{doc['id']}", headers=KEY).json()
    assert d["status"] == "queued" and d["error"] is None
    assert d["events"][-1]["detail"]["retry_scheduled"] is True

    from app.db import SessionLocal
    from app.models import Document
    with SessionLocal() as s:
        job_id = s.get(Document, doc["id"]).job_id
    # the retry, as RQ holds it: scheduled under the document's job id
    job = get_queue().enqueue_in(timedelta(minutes=5), "app.tasks.process_document", doc["id"], job_id=job_id)
    try:
        assert client.post(f"/documents/{doc['id']}/reprocess", headers=KEY).status_code == 409
        assert client.post("/documents/reprocess-failed", headers=KEY).json()["requeued"] == []
    finally:
        job.delete()


def test_last_failed_attempt_is_marked_failed(client, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.ai.llm import LLMError

    def outage(*a, **k):
        raise LLMError("Gemini API error 503")
    monkeypatch.setattr(extractor, "generate_json", outage)
    monkeypatch.setattr(documents_api, "enqueue_document", lambda doc_id, job_id=None: None)
    monkeypatch.setattr(tasks, "get_current_job", lambda: SimpleNamespace(should_retry=False))
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    with pytest.raises(LLMError):
        tasks.process_document(doc["id"])
    d = client.get(f"/documents/{doc['id']}", headers=KEY).json()
    assert d["status"] == "failed" and d["error"] == "Processing failed"


def test_reprocess_failed_skips_document_a_worker_still_holds(client, tmp_path, monkeypatch):
    from app.db import SessionLocal
    from app.jobs import DocumentLock
    from app.models import Document
    monkeypatch.setattr(documents_api, "enqueue_document", lambda doc_id, job_id=None: None)
    (doc,) = upload(client, make_pdf(tmp_path / "a.pdf", invoice_text("A-1")))
    with SessionLocal() as s:
        s.get(Document, doc["id"]).status = "failed"
        s.commit()
    held = DocumentLock(doc["id"])
    assert held.acquire()
    try:
        assert client.post("/documents/reprocess-failed", headers=KEY).json()["requeued"] == []
    finally:
        held.release()
    assert client.post("/documents/reprocess-failed", headers=KEY).json()["requeued"] == [doc["id"]]


# ---------- upload guardrails ----------

def test_upload_refuses_corrupted_and_unreadable_files(client, tmp_path):
    from PIL import Image
    good = make_pdf(tmp_path / "a.pdf", invoice_text("A-1"))
    cut = tmp_path / "cut.pdf"
    cut.write_bytes(good.read_bytes()[:300])
    blank = tmp_path / "blank.png"
    Image.new("L", (1200, 1600), 255).save(blank)
    zipped = tmp_path / "ledger.xlsx"
    zipped.write_bytes(b"PK\x03\x04 not a zip")
    docs = upload(client, good, cut, blank, zipped)
    assert docs[0]["status"] == "queued" and docs[0]["warnings"] == []
    assert [d.get("error", "")[:14] for d in docs[1:]] == ["Corrupted PDF:", "The image is b", "Corrupted XLSX"]
    assert all("id" not in d for d in docs[1:])  # nothing stored or queued
    assert client.get("/documents", headers=KEY).json()["total"] == 1
    assert len([p for p in Path(settings.upload_dir).rglob("*") if p.is_file()]) == 1  # refused files are deleted


def test_poor_photo_accepted_with_warning_and_graded(client):
    from pathlib import Path
    photo = Path(__file__).resolve().parents[1] / "eval" / "dataset" / "photo_04_poor.jpg"
    (doc,) = upload(client, photo)
    assert "id" in doc and "poor quality" in doc["warnings"][0]
    d = client.get(f"/documents/{doc['id']}", headers=KEY).json()
    assert d["pages"][0]["quality"]["grade"] == "poor"
    uploaded, = [e for e in d["events"] if e["event"] == "uploaded"]
    assert uploaded["detail"]["image_quality"][0]["grade"] == "poor"
    assert "image_quality" in [e["event"] for e in d["events"]]


def test_upload_refuses_unsupported_files_with_advice(client, tmp_path):
    (tmp_path / "invoice.docx").write_bytes(b"PK\x03\x04")
    (tmp_path / "ledger.csv").write_bytes(b"<!DOCTYPE html><html><script>alert(1)</script></html>")
    (tmp_path / "IMG_1.jpg").write_bytes(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64)
    docs = upload(client, tmp_path / "invoice.docx", tmp_path / "ledger.csv", tmp_path / "IMG_1.jpg")
    errors = [d["error"] for d in docs]
    assert errors[0].startswith(".docx files (a Word document) aren't supported. Save or print it as PDF")
    assert errors[1].startswith("This file is a web page (HTML), which isn't supported")
    assert errors[2].startswith("This file is an iPhone HEIC photo, which isn't supported. Export it as JPEG")
    assert client.get("/documents", headers=KEY).json()["total"] == 0
    import os
    assert [p for p in Path(settings.upload_dir).rglob("*") if p.is_file()] == []
