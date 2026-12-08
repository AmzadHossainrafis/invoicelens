"""Recovery loop: finds documents whose processing was lost and re-queues them.

  python -m app.maintenance

A document is lost when
- it is 'processing' / 'extracting_fields' but no worker holds its lock (the worker died), or
- it has been 'queued' for over QUEUED_GRACE seconds but its job is gone from Redis
  (e.g. Redis restarted without persistence, or enqueueing failed).
It is re-queued until it has used MAX_ATTEMPTS attempts; then it's marked failed so a
person can look at it (and use Reprocess).

It also fills in search embeddings that were skipped while the embedding API was unavailable
(quota exhausted, outage), so those documents become semantically searchable later.
"""
import logging
import os
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .ai.embeddings import EmbeddingUnavailable, cooldown_active, embed_texts, invoice_summary
from .config import settings
from .db import SessionLocal, init_db
from .logging_setup import rotate_logs, setup_logging
from .jobs import MAX_ATTEMPTS, is_running, new_job_id
from .models import Document, DocumentPage, Invoice, ProcessingEvent
from .tasks import MIN_WORDS_TO_EMBED, enqueue_document

log = logging.getLogger("invoicelens.maintenance")
INTERVAL = 20
QUEUED_GRACE = 60
BUSY = ("queued", "processing", "extracting_fields")
MAINTENANCE_LOCK = 7_731_002
DONE = ("completed", "needs_review")
BACKFILL_BATCH = 50


def recover_stale(session: Session) -> dict[str, list[str]]:
    # only one maintenance process acts at a time
    if not session.scalar(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": MAINTENANCE_LOCK}):
        return {"requeued": [], "failed": []}
    now = datetime.now(timezone.utc)
    requeue, failed = [], []
    for d in session.scalars(select(Document).where(Document.status.in_(BUSY))):
        if is_running(d):
            continue
        if d.status == "queued" and d.updated_at and d.updated_at > now - timedelta(seconds=QUEUED_GRACE):
            continue  # just queued; give the enqueue a moment
        was = d.status
        if d.attempts >= MAX_ATTEMPTS:
            d.status = "failed"
            d.error = (f"Processing was interrupted {d.attempts} times (worker crash or restart). "
                       "Use Reprocess to try again.")
            session.add(ProcessingEvent(document_id=d.id, event="gave_up_after_interruptions",
                                        detail={"was": was, "attempts": d.attempts}))
            failed.append(d.id)
        else:
            d.status = "queued"
            d.job_id = new_job_id(d.id)
            session.add(ProcessingEvent(document_id=d.id, event="recovered_lost_job",
                                        detail={"was": was, "attempts": d.attempts}))
            requeue.append((d.id, d.job_id))
    session.commit()
    for doc_id, job_id in requeue:  # enqueue only after the new job_id is committed
        enqueue_document(doc_id, job_id)
    return {"requeued": [i for i, _ in requeue], "failed": failed}


def backfill_embeddings(session: Session) -> int:
    """Embed invoices/pages of finished documents that have none yet. Returns how many."""
    if not settings.gemini_api_key or cooldown_active():  # embeddings are Gemini only: no key, nothing to do
        return 0
    if not session.scalar(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": MAINTENANCE_LOCK}):
        return 0
    invoices = session.scalars(
        select(Invoice).join(Document).where(Invoice.embedding.is_(None), Document.status.in_(DONE))
        .limit(BACKFILL_BATCH)).all()
    # same rule as indexing: text/OCR pages with enough words (sheet dumps and stubs are never embedded)
    pages = session.scalars(
        select(DocumentPage).join(Document).where(
            DocumentPage.embedding.is_(None), DocumentPage.method.in_(("text", "ocr")),
            Document.status.in_(DONE),
            text("array_length(regexp_split_to_array(btrim(document_pages.text), '\\s+'), 1) >= :n")
            .bindparams(n=MIN_WORDS_TO_EMBED))
        .limit(BACKFILL_BATCH)).all()
    if not invoices and not pages:
        session.commit()
        return 0
    try:
        vecs = embed_texts([invoice_summary(i) for i in invoices] + [p.text for p in pages])
    except EmbeddingUnavailable:
        session.rollback()
        return 0
    for obj, vec in zip([*invoices, *pages], vecs):
        obj.embedding = vec
    for doc_id in {o.document_id for o in [*invoices, *pages]}:
        session.add(ProcessingEvent(document_id=doc_id, event="embeddings_backfilled"))
    session.commit()
    return len(vecs)


def main() -> None:
    setup_logging()
    init_db()
    log.info("maintenance loop started (every %ss)", INTERVAL)
    while True:
        session = SessionLocal()
        try:
            res = recover_stale(session)
            if res["requeued"] or res["failed"]:
                log.warning("recovered=%s gave_up=%s", res["requeued"], res["failed"])
            if n := backfill_embeddings(session):
                log.info("backfilled %s embeddings", n)
        except Exception:  # noqa: BLE001  keep the loop alive
            log.exception("maintenance pass failed")
            session.rollback()
        finally:
            session.close()
        if settings.log_file:  # the log files of every service share this folder
            rotate_logs(os.path.dirname(settings.log_file))
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
