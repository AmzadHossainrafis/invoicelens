"""Background jobs, run by the RQ worker.

Pipeline: extract text -> invoice check -> AI extraction -> validation -> cross-checks -> status.
"""
import logging
import time

from rq import get_current_job
from sqlalchemy import select

from .ai.classifier import InvoiceCheck, check_invoice, message as not_invoice_message
from .ai.extractor import PageText, extract_invoices, extract_invoices_vision
from .ai.llm import QuotaExhausted
from .ai.sheet_extractor import extract_from_table
from .config import settings
from .db import SessionLocal
from .extraction import ExtractionError, extract
from .extraction.render import render_page
from .models import (Document, DocumentPage, Invoice, LineItem, ProcessingEvent,
                     ValidationIssue)
from .validation import needs_review, validate_invoice
from .ai.embeddings import embed_texts, invoice_summary
from .validation.crosscheck import (clear_cross_issues, crosscheck_invoice, norm_number,
                                    refresh_review_flags)
from .validation.service import lock, resync_doc_status
from .jobs import DocumentLock, enqueue, new_job_id
from .logging_setup import document_id_var, setup_logging
from .metrics import count

log = logging.getLogger("invoicelens.tasks")
setup_logging()  # workers import this module: configure logging in every job process
# What users see when processing fails for any reason other than a bad file. AI/API error details
# (quota, rate limits, model output) are never shown to users; they go to the worker log only.
FAILED_MSG = "Processing failed"
PAGE_COMMIT_EVERY = 25
MIN_WORDS_TO_EMBED = 12
VISION_BATCH = 40  # pages rendered into memory at a time
VISION_WIDTH = 1600


def enqueue_document(doc_id: str, job_id: str | None = None) -> None:
    """Callers should store job_id on the document (and commit) first, so a lost job is detectable."""
    enqueue(process_document, doc_id, job_id or new_job_id(doc_id))


def _log(session, doc: Document, event: str, **detail) -> None:
    session.add(ProcessingEvent(document_id=doc.id, event=event, detail=detail or None))


def _set_status(session, doc: Document, status: str, **detail) -> None:
    doc.status = status
    _log(session, doc, "status_change", status=status, **detail)
    session.commit()


def _extract_pages(session, doc: Document) -> list[DocumentPage]:
    session.query(DocumentPage).filter_by(document_id=doc.id).delete()  # idempotent on retry
    pages, count = [], 0
    for page in extract(doc.stored_path):
        row = DocumentPage(document_id=doc.id, workspace_id=doc.workspace_id,
                           page_no=page.page_no, label=page.label,
                           text=page.text, method=page.method,
                           ocr_confidence=page.ocr_confidence, tables=page.tables,
                           quality=page.quality)
        session.add(row)
        pages.append(row)
        count += 1
        if count % PAGE_COMMIT_EVERY == 0:
            doc.page_count = count  # live progress for the UI
            session.commit()
    doc.page_count = count
    failed = [p.page_no for p in pages if p.method == "error"]
    if failed:
        _log(session, doc, "page_errors", pages=failed[:100], count=len(failed))
    bad = [{"page": p.page_no, "grade": p.quality["grade"], "problems": p.quality["problems"]}
           for p in pages if p.quality and p.quality.get("grade") in ("poor", "unusable")]
    if bad:
        _log(session, doc, "image_quality", pages=bad[:100], count=len(bad))
    session.commit()
    return pages


def _blank(p: DocumentPage) -> bool:
    return (getattr(p, "quality", None) or {}).get("grade") == "blank"


def _scanned(pages: list[DocumentPage]) -> list[DocumentPage]:
    """OCR'd pages worth reading; blank pages (no writing at all) never go to Gemini."""
    return [p for p in pages if p.method == "ocr" and not _blank(p)]


def _quality_problems(inv: dict, by_no: dict[int, DocumentPage]) -> list[dict]:
    """Poor or unreadable page images under this invoice (IMAGE_QUALITY in validation)."""
    first = inv.get("page_start") or 0
    out = []
    for n in range(first, (inv.get("page_end") or first) + 1):
        q = getattr(by_no.get(n), "quality", None)
        if q and q.get("grade") in ("poor", "unusable"):
            out.append({"page": n, "grade": q["grade"], "problems": q["problems"]})
    return out


def _vision_pages(pages: list[DocumentPage]) -> list[int]:
    """Scanned pages whose OCR is too unreliable to extract from: Gemini reads the image instead."""
    ocr = _scanned(pages)
    if settings.vision_mode == "off" or not ocr:
        return []
    if settings.vision_mode != "always":
        ocr = [p for p in ocr if (p.ocr_confidence or 0) < settings.vision_ocr_threshold]
    return [p.page_no for p in ocr][: settings.vision_max_pages]


def _run_vision(doc: Document, pages: list[DocumentPage], page_nos: list[int]) -> list[dict]:
    by_no = {p.page_no: PageText(p.page_no, p.text, p.ocr_confidence) for p in pages}
    out = []
    for i in range(0, len(page_nos), VISION_BATCH):
        batch = page_nos[i:i + VISION_BATCH]
        images = [(n, render_page(doc.stored_path, doc.file_type, n, VISION_WIDTH, "JPEG")) for n in batch]
        out += extract_invoices_vision(images, by_no)
    return out


def _is_spreadsheet(pages: list[DocumentPage]) -> bool:
    return any(p.method == "table" for p in pages)


def _check_invoice(doc: Document, pages: list[DocumentPage]) -> InvoiceCheck | None:
    """Is this an invoice at all? None when it can't be judged; the document then continues."""
    readable = [p for p in pages if not _blank(p)]
    if not settings.invoice_check or not readable:
        return None
    if any(p.method == "error" or p.label == "REPAIRED" for p in readable):
        return None  # pages are missing: the invoice may be on one of them
    try:
        return check_invoice(readable, lambda n, width: render_page(
            doc.stored_path, doc.file_type, n, width, "JPEG"))
    except Exception as e:  # noqa: BLE001  never lose a document over this check
        log.warning("invoice check failed (%s); continuing without it", type(e).__name__)
        return None


def _stop_not_invoice(session, doc: Document, document_type: str, started: float) -> None:
    save_invoices(session, doc, [])  # a re-run replaces whatever an earlier run saved
    doc.document_type = document_type
    doc.error = not_invoice_message(document_type)
    doc.processing_ms = int((time.perf_counter() - started) * 1000)
    _set_status(session, doc, "not_invoice", document_type=document_type, ms=doc.processing_ms)
    log.info("processing finished: not_invoice (%s), %.1fs", document_type, doc.processing_ms / 1000,
             extra={"status": "not_invoice", "processing_ms": doc.processing_ms})
    count("documents_processed", status="not_invoice", file_type=doc.file_type)


def _ai_extract(doc: Document, pages: list[DocumentPage]) -> list[dict]:
    vision = _vision_pages(pages)
    text_pages = [PageText(p.page_no, p.text, p.ocr_confidence)
                  for p in pages if p.method in ("text", "ocr") and p.page_no not in vision]
    invoices = extract_invoices(text_pages) if text_pages else []
    if settings.vision_mode == "auto" and not vision and not invoices:
        # OCR text looked fine but no invoice was found in it: let vision look at the scans once
        vision = [p.page_no for p in _scanned(pages)][: settings.vision_max_pages]
    if vision:
        invoices += _run_vision(doc, pages, vision)
    for p in pages:
        if p.method == "table" and p.tables:
            t = p.tables[0]
            invoices += extract_from_table(t["columns"], t["rows"], p.page_no)
    if any(p.label == "REPAIRED" for p in pages):
        for inv in invoices:
            inv["source_damaged"] = True
    by_no = {p.page_no: p for p in pages}
    for inv in invoices:
        if problems := _quality_problems(inv, by_no):
            inv["image_quality"] = problems
    return sorted(invoices, key=lambda i: (i.get("page_start") or 0))


def save_invoices(session, doc: Document, extracted: list[dict]) -> list[Invoice]:
    """Replace this document's invoices, validate them and cross-check them against the other
    invoices of the same workspace."""
    lock(session)
    old_ids = list(session.scalars(select(Invoice.id).where(Invoice.document_id == doc.id)))
    touched = clear_cross_issues(session, old_ids)
    for inv in session.scalars(select(Invoice).where(Invoice.document_id == doc.id)):
        session.delete(inv)
    session.flush()

    saved = []
    for data in extracted:
        issues = validate_invoice(data)
        inv = Invoice(
            document_id=doc.id, workspace_id=doc.workspace_id,
            page_start=data.get("page_start"), page_end=data.get("page_end"),
            invoice_number=data.get("invoice_number"),
            invoice_number_norm=norm_number(data.get("invoice_number")),
            invoice_date=data.get("invoice_date"), supplier_name=data.get("supplier_name"),
            customer_name=data.get("customer_name"), subtotal=data.get("subtotal"),
            tax=data.get("tax"), total=data.get("total"), currency=data.get("currency"),
            confidence=data.get("confidence"), source=data.get("source", "llm"),
            raw_llm={k: v for k, v in data.items() if k != "line_items"},
            needs_review=needs_review(issues))
        inv.line_items = [LineItem(position=i, **it) for i, it in enumerate(data["line_items"], 1)]
        inv.issues = [ValidationIssue(**i) for i in issues]
        session.add(inv)
        saved.append(inv)
    session.flush()

    checked: set[str] = set()
    for inv in saved:  # pairs inside this document are compared once, not from both sides
        touched |= crosscheck_invoice(session, inv, skip=checked)
        checked.add(inv.id)
    refresh_review_flags(session, touched)
    # other documents whose invoices gained/lost cross-check errors update their status
    others = touched - {i.id for i in saved}
    if others:
        resync_doc_status(session, set(session.scalars(
            select(Invoice.document_id).where(Invoice.id.in_(others)))) - {doc.id})
    return saved


def index_for_search(session, doc: Document, pages: list[DocumentPage],
                     invoices: list[Invoice]) -> None:
    """Embed invoices and pages. Failure here never fails the document: keyword search still works."""
    try:
        if invoices:
            for inv, vec in zip(invoices, embed_texts([invoice_summary(i) for i in invoices])):
                inv.embedding = vec
        # skip near-empty pages and raw sheet dumps: they add noise to semantic ranking
        # (spreadsheet rows are still searchable through their invoice embeddings)
        text_pages = [p for p in pages if p.method in ("text", "ocr")
                      and len(p.text.split()) >= MIN_WORDS_TO_EMBED]
        if text_pages:
            for p, vec in zip(text_pages, embed_texts([p.text for p in text_pages])):
                p.embedding = vec
        session.commit()
    except Exception:
        log.warning("embedding failed; the maintenance loop fills it in later", exc_info=True)
        session.rollback()
        _log(session, doc, "embedding_failed")
        session.commit()


def _retry_pending() -> bool:
    """True when this run is an RQ job whose retry policy will run it again after this failure
    (checked before RQ uses up the retry). False outside a worker."""
    job = get_current_job()
    return bool(job and job.should_retry)


def _safe_error(e: Exception, doc: Document) -> str:
    """Never expose server paths or stored file names to API clients."""
    msg = str(e).replace(doc.stored_path, doc.filename)
    msg = msg.replace(settings.upload_dir.rstrip("/") + "/", "")
    return msg[:2000]


def process_document(doc_id: str) -> None:
    # every log line of this job, its extraction threads included, names the document
    token = document_id_var.set(doc_id)
    try:
        _process_document(doc_id)
    finally:
        document_id_var.reset(token)


def _process_document(doc_id: str) -> None:
    doc_lock = DocumentLock(doc_id)
    session = SessionLocal()
    if not doc_lock.acquire():
        # another worker is already on this document (e.g. a recovered job raced a retry)
        if session.get(Document, doc_id):
            session.add(ProcessingEvent(document_id=doc_id, event="duplicate_run_skipped"))
            session.commit()
        session.close()
        return
    try:
        doc = session.get(Document, doc_id)
        if doc is None:
            return
        doc.attempts += 1
        doc.error = doc.document_type = None
        log.info("processing started: %s file, attempt %s", doc.file_type, doc.attempts)
        _set_status(session, doc, "processing", attempt=doc.attempts)
        started = time.perf_counter()

        pages = _extract_pages(session, doc)
        # spreadsheets are checked below, and only if mapping their columns finds no invoices
        if not _is_spreadsheet(pages) and (checked := _check_invoice(doc, pages)):
            _log(session, doc, "invoice_check", document_type=checked.document_type,
                 confidence=round(checked.confidence, 2))
            if checked.stops:
                _stop_not_invoice(session, doc, checked.document_type, started)
                return
            doc.document_type = checked.document_type
        _set_status(session, doc, "extracting_fields", pages=len(pages))

        if any(p.label == "REPAIRED" for p in pages):
            _log(session, doc, "file_repaired", note="damaged file; content may be incomplete")
        extracted = _ai_extract(doc, pages)
        if not extracted and _is_spreadsheet(pages):
            checked = _check_invoice(doc, pages)  # it may still be an invoice laid out as a form
            if checked and checked.stops:
                _stop_not_invoice(session, doc, "spreadsheet", started)
                return
        invoices = save_invoices(session, doc, extracted)
        session.commit()
        index_for_search(session, doc, pages, invoices)
        doc.processing_ms = int((time.perf_counter() - started) * 1000)

        if not invoices:
            doc.error = ("The file is damaged and no invoice could be recovered"
                         if any(p.label == "REPAIRED" for p in pages)
                         else "No invoice or receipt found in this document")
            final = "needs_review"
        else:
            final = "needs_review" if any(i.needs_review for i in invoices) else "completed"
        _set_status(session, doc, final, invoices=len(invoices), ms=doc.processing_ms)
        log.info("processing finished: %s, %s page(s), %s invoice(s), %.1fs", final, len(pages),
                 len(invoices), doc.processing_ms / 1000,
                 extra={"status": final, "pages": len(pages), "invoices": len(invoices),
                        "processing_ms": doc.processing_ms})
        count("documents_processed", status=final, file_type=doc.file_type)
        count("invoices_extracted", len(invoices))

    except ExtractionError as e:
        # bad file (corrupted, password-protected...): retrying won't help, and the reason
        # helps the user, so it is shown
        session.rollback()
        doc = session.get(Document, doc_id)
        doc.error = _safe_error(e, doc)
        log.warning("processing failed, unreadable file: %s", doc.error.replace(doc.filename, "<file>"))  # no file names in logs
        _set_status(session, doc, "failed", error=doc.error, retryable=False)
        count("documents_processed", status="failed", file_type=doc.file_type)
    except QuotaExhausted:
        # quota resets in hours: retrying now won't help; the user re-runs it with Reprocess
        log.exception("processing failed: AI quota exhausted")
        session.rollback()
        doc = session.get(Document, doc_id)
        doc.error = FAILED_MSG
        _set_status(session, doc, "failed", error=FAILED_MSG, retryable=False)
        count("documents_processed", status="failed", file_type=doc.file_type)
    except Exception:
        # LLM outage, DB error, OCR crash...: details to the log only; let RQ retry
        log.exception("processing failed (RQ retries it if attempts remain)")
        session.rollback()
        doc = session.get(Document, doc_id)
        if _retry_pending():
            # RQ runs this job again shortly: the document is still waiting, not failed, so
            # Reprocess (which would start a second, overlapping run) is refused meanwhile
            _set_status(session, doc, "queued", error=FAILED_MSG, retry_scheduled=True)
        else:
            doc.error = FAILED_MSG
            _set_status(session, doc, "failed", error=FAILED_MSG, retryable=True)
            count("documents_processed", status="failed", file_type=doc.file_type)
        raise
    finally:
        doc_lock.release()
        session.close()
