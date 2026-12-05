"""Recovery loop: finds documents whose processing was lost and re-queues them.

  python -m app.maintenance

A document is lost when
- it is 'processing' / 'extracting_fields' but no worker holds its lock (the worker died), or
- it has been 'queued' for over QUEUED_GRACE seconds but its job is gone from Redis
  (e.g. Redis restarted without persistence, or enqueueing failed).
It is re-queued until it has used MAX_ATTEMPTS attempts; then it's marked failed so a
person can look at it (and use Reprocess).
"""
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .db import SessionLocal, init_db
from .jobs import MAX_ATTEMPTS, is_running, new_job_id
from .models import Document, ProcessingEvent
from .tasks import enqueue_document

log = logging.getLogger("invoicelens.maintenance")
INTERVAL = 20
QUEUED_GRACE = 60
BUSY = ("queued", "processing", "extracting_fields")
MAINTENANCE_LOCK = 7_731_002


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


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    init_db()
    log.info("maintenance loop started (every %ss)", INTERVAL)
    while True:
        session = SessionLocal()
        try:
            res = recover_stale(session)
            if res["requeued"] or res["failed"]:
                log.warning("recovered=%s gave_up=%s", res["requeued"], res["failed"])
        except Exception:  # noqa: BLE001  keep the loop alive
            log.exception("maintenance pass failed")
            session.rollback()
        finally:
            session.close()
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
