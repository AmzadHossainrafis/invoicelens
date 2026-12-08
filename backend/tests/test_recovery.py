"""Worker-crash recovery: lost jobs are re-queued, live ones are left alone (needs Postgres + Redis)."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import update

from app import maintenance, tasks
from app.jobs import MAX_ATTEMPTS, DocumentLock, is_locked
from app.models import Document


@pytest.fixture
def requeued(monkeypatch):
    calls = []
    monkeypatch.setattr(maintenance, "enqueue_document", lambda doc_id, job_id: calls.append((doc_id, job_id)))
    return calls


def make_doc(s, status, attempts=1, age_s=0, job_id=None):
    d = Document(filename="x.pdf", stored_path="/nope.pdf", file_type="pdf", size_bytes=1,
                 sha256="x", status=status, attempts=attempts, job_id=job_id)
    s.add(d)
    s.flush()
    if age_s:
        s.execute(update(Document).where(Document.id == d.id)
                  .values(updated_at=datetime.now(timezone.utc) - timedelta(seconds=age_s)))
    s.commit()
    return d


def test_crashed_worker_document_is_requeued(db_session, requeued):
    d = make_doc(db_session, "processing")  # status says processing, but nobody holds the lock
    res = maintenance.recover_stale(db_session)
    db_session.refresh(d)
    assert res["requeued"] == [d.id] and d.status == "queued"
    assert requeued == [(d.id, d.job_id)]
    assert d.events[-1].event == "recovered_lost_job"


def test_document_being_processed_is_left_alone(db_session, requeued):
    d = make_doc(db_session, "extracting_fields")
    lock = DocumentLock(d.id)
    assert lock.acquire()
    try:
        assert maintenance.recover_stale(db_session)["requeued"] == []
        db_session.refresh(d)
        assert d.status == "extracting_fields" and requeued == []
    finally:
        lock.release()
    assert not is_locked(d.id)


def test_gives_up_after_max_attempts(db_session, requeued):
    d = make_doc(db_session, "processing", attempts=MAX_ATTEMPTS)
    res = maintenance.recover_stale(db_session)
    db_session.refresh(d)
    assert res["failed"] == [d.id] and d.status == "failed"
    assert "Reprocess" in d.error and requeued == []


def test_lost_queued_job_requeued_after_grace(db_session, requeued):
    fresh = make_doc(db_session, "queued", attempts=0, job_id="doc-missing-1")
    old = make_doc(db_session, "queued", attempts=0, age_s=300, job_id="doc-missing-2")
    res = maintenance.recover_stale(db_session)
    assert res["requeued"] == [old.id]  # fresh one is still inside the grace period
    db_session.refresh(fresh)
    assert fresh.status == "queued"


def test_second_concurrent_run_is_skipped(db_session):
    d = make_doc(db_session, "queued", attempts=0)
    lock = DocumentLock(d.id)
    assert lock.acquire()  # first worker is running
    try:
        tasks.process_document(d.id)  # second worker: must not touch the document
        db_session.refresh(d)
        assert d.attempts == 0 and d.status == "queued"
        assert d.events[-1].event == "duplicate_run_skipped"
    finally:
        lock.release()


def test_lock_released_after_processing_even_on_failure(db_session):
    d = make_doc(db_session, "queued", attempts=0)  # file doesn't exist -> fails
    with pytest.raises(Exception):
        tasks.process_document(d.id)
    assert not is_locked(d.id)


# ---------- embeddings: quota cooldown and backfill ----------

@pytest.fixture
def no_cooldown():
    from app.ai import embeddings
    r = embeddings._redis()
    r.delete(embeddings.COOLDOWN_KEY)
    yield
    r.delete(embeddings.COOLDOWN_KEY)


def test_quota_error_starts_shared_cooldown(monkeypatch, no_cooldown):
    """An exhausted quota must cost later documents nothing, not a minute of backoff each."""
    from types import SimpleNamespace
    from google.genai import errors
    from app.ai import embeddings
    calls = []

    def quota(**_):
        calls.append(1)
        raise errors.APIError(429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}})
    monkeypatch.setattr(embeddings, "client", lambda: SimpleNamespace(models=SimpleNamespace(embed_content=quota)))
    monkeypatch.setattr(embeddings.time, "sleep", lambda s: None)
    with pytest.raises(embeddings.EmbeddingUnavailable):
        embeddings.embed_texts(["a"])
    assert len(calls) == 2 and embeddings.cooldown_active()  # one quick retry, then cooldown
    with pytest.raises(embeddings.EmbeddingUnavailable):
        embeddings.embed_texts(["b"])
    assert len(calls) == 2  # no API call while cooling down


def test_backfill_embeds_what_was_skipped(db_session, monkeypatch, no_cooldown):
    from app.models import DocumentPage, Invoice
    d = make_doc(db_session, "completed")
    inv = Invoice(document_id=d.id, invoice_number="BF-1", total=10)
    long_page = DocumentPage(document_id=d.id, page_no=1, method="text", text="word " * 30)
    stub = DocumentPage(document_id=d.id, page_no=2, method="text", text="page 2 of 2")
    sheet = DocumentPage(document_id=d.id, page_no=3, method="table", text="a b c " * 30)
    db_session.add_all([inv, long_page, stub, sheet])
    db_session.commit()
    sent = []
    monkeypatch.setattr(maintenance.settings, "gemini_api_key", "test")
    monkeypatch.setattr(maintenance, "embed_texts", lambda texts: sent.extend(texts) or [[0.1] * 768] * len(texts))
    assert maintenance.backfill_embeddings(db_session) == 2
    for o in (inv, long_page, stub, sheet):
        db_session.refresh(o)
    assert inv.embedding is not None and long_page.embedding is not None
    assert stub.embedding is None and sheet.embedding is None  # never embedded by design
    assert maintenance.backfill_embeddings(db_session) == 0  # nothing left: no API call
    assert len(sent) == 2


def test_backfill_waits_during_cooldown(db_session, monkeypatch, no_cooldown):
    from app.ai import embeddings
    from app.models import Invoice
    d = make_doc(db_session, "completed")
    db_session.add(Invoice(document_id=d.id, invoice_number="BF-2"))
    db_session.commit()
    embeddings._start_cooldown()
    monkeypatch.setattr(maintenance, "embed_texts", lambda t: pytest.fail("called during cooldown"))
    assert maintenance.backfill_embeddings(db_session) == 0


def test_backfill_does_nothing_without_a_gemini_key(db_session, monkeypatch, no_cooldown):
    """Embeddings are Gemini only: without a key, a quiet no-op, not an error every 20 s."""
    from app.models import Invoice
    d = make_doc(db_session, "completed")
    db_session.add(Invoice(document_id=d.id, invoice_number="BF-3"))
    db_session.commit()
    monkeypatch.setattr(maintenance.settings, "gemini_api_key", "")
    monkeypatch.setattr(maintenance, "embed_texts", lambda t: pytest.fail("called without a key"))
    assert maintenance.backfill_embeddings(db_session) == 0
