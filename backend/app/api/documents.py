import hashlib
import logging
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from sqlalchemy import func, select

from ..auth import Ctx, tenant
from ..config import settings
from ..extraction import ExtractionError
from ..extraction.filetypes import SUPPORTED_EXT, extension_message
from ..extraction.integrity import check_file
from ..extraction.render import PageOutOfRange, render_page
from ..models import Document, Invoice, ProcessingEvent, ValidationIssue
from ..jobs import is_running, new_job_id
from ..tasks import enqueue_document
from ..metrics import UPLOADS_REFUSED, refusal_reason
from .common import doc_summary, events_out, invoice_out, owned, require_api_key

router = APIRouter(dependencies=[Depends(require_api_key)], tags=["documents"])
log = logging.getLogger("invoicelens.documents")  # document ids, types and sizes: never file names

MEDIA = {"pdf": "application/pdf", "csv": "text/csv", "xls": "application/vnd.ms-excel",
         "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
MAX_FILES_PER_REQUEST = 100
CHUNK = 1024 * 1024
BUSY = {"queued", "processing", "extracting_fields"}


async def _save_upload(f: UploadFile, workspace_id: str) -> tuple[Path, int, str]:
    """Stream to disk under a random name, in the workspace's own folder; enforce the size limit;
    hash for duplicate detection."""
    folder = Path(settings.upload_dir) / workspace_id
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{uuid.uuid4()}{Path(f.filename or '').suffix.lower()}"
    limit = settings.max_upload_mb * CHUNK
    size, h = 0, hashlib.sha256()
    with open(dest, "wb") as out:
        while chunk := await f.read(CHUNK):
            size += len(chunk)
            if size > limit:
                out.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, f"{f.filename}: larger than {settings.max_upload_mb} MB")
            h.update(chunk)
            out.write(chunk)
    return dest, size, h.hexdigest()


@router.post("/documents", status_code=202, summary="Upload one or more documents")
async def upload_documents(files: list[UploadFile], ctx: Ctx = Depends(tenant)):
    ctx.require("member")
    session = ctx.db
    if len(files) > MAX_FILES_PER_REQUEST:
        raise HTTPException(413, f"At most {MAX_FILES_PER_REQUEST} files per request")
    results = []
    for f in files:
        name = Path(f.filename or "upload").name[:255]
        if Path(name).suffix.lower() not in SUPPORTED_EXT:  # guardrail 1: by name, before saving
            results.append({"filename": name, "error": extension_message(name)})
            UPLOADS_REFUSED.labels("unsupported_type").inc()
            log.info("upload refused: unsupported_type (%s)", Path(name).suffix.lower() or "no extension")
            continue
        dest, size, sha = await _save_upload(f, ctx.workspace_id)
        try:
            # guardrails: corrupted, password-protected and unreadable files are refused here,
            # before anything is stored or queued (CPU work: kept off the event loop)
            check = await run_in_threadpool(check_file, dest)
        except ExtractionError as e:
            dest.unlink(missing_ok=True)
            results.append({"filename": name, "error": str(e).replace(dest.name, name)})
            UPLOADS_REFUSED.labels(refusal_reason(str(e))).inc()
            log.info("upload refused: %s (%s bytes)", refusal_reason(str(e)), size)
            continue
        dup = session.scalar(select(Document.id).where(Document.workspace_id == ctx.workspace_id,
                                                       Document.sha256 == sha).limit(1))
        doc = Document(filename=name, stored_path=str(dest), file_type=check.kind, size_bytes=size, sha256=sha,
                       workspace_id=ctx.workspace_id, uploaded_by=ctx.user_id)
        session.add(doc)
        session.flush()
        detail = {k: v for k, v in {"duplicate_of": dup, "warnings": check.warnings,
                                    "image_quality": check.image_quality}.items() if v}
        session.add(ProcessingEvent(document_id=doc.id, event="uploaded", detail=detail or None,
                                    user_id=ctx.user_id))
        doc.job_id = new_job_id(doc.id)
        session.commit()
        enqueue_document(doc.id, doc.job_id)
        log.info("upload accepted: document %s, %s, %s bytes%s%s", doc.id, check.kind, size,
                 f", {len(check.warnings)} warning(s)" if check.warnings else "",
                 ", same file as an earlier upload" if dup else "")
        results.append({**doc_summary(doc), "duplicate_file_of": dup, "warnings": check.warnings})
    return {"documents": results}


@router.get("/documents", summary="List documents with filters")
def list_documents(status: str | None = None, file_type: str | None = None,
                   q: str | None = Query(None, description="filename contains"),
                   limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                   ctx: Ctx = Depends(tenant)):
    session = ctx.db
    query = select(Document).where(Document.workspace_id == ctx.workspace_id)
    if status:
        query = query.where(Document.status == status)
    if file_type:
        query = query.where(Document.file_type == file_type)
    if q:
        query = query.where(Document.filename.ilike(f"%{q}%"))
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    rows = session.scalars(query.order_by(Document.created_at.desc()).limit(limit).offset(offset))
    counts = dict(session.execute(
        select(Invoice.document_id, func.count()).where(Invoice.workspace_id == ctx.workspace_id)
        .group_by(Invoice.document_id)).all())
    return {"total": total, "documents": [
        {**doc_summary(d), "invoice_count": counts.get(d.id, 0)} for d in rows]}


@router.get("/documents/{doc_id}", summary="Document status, invoices, issues and history")
def get_document(doc_id: str, include_text: bool = False, ctx: Ctx = Depends(tenant)):
    doc = owned(ctx, Document, doc_id, "Document")
    out = {**doc_summary(doc), "can_edit": ctx.can_edit(doc)}
    out["pages"] = [{"page_no": p.page_no, "label": p.label, "method": p.method,
                     "ocr_confidence": p.ocr_confidence, "quality": p.quality,
                     **({"text": p.text, "tables": p.tables} if include_text else {})}
                    for p in doc.pages]
    out["invoices"] = [invoice_out(i) for i in doc.invoices]
    out["events"] = events_out(ctx, doc.events)
    return out


@router.get("/documents/{doc_id}/file", summary="Download the original file")
def download_file(doc_id: str, ctx: Ctx = Depends(tenant)):
    doc = owned(ctx, Document, doc_id, "Document")
    path = Path(doc.stored_path)
    if not path.is_file():
        raise HTTPException(410, "File no longer stored")
    media = MEDIA.get(doc.file_type) or {".png": "image/png", ".tif": "image/tiff",
                                         ".tiff": "image/tiff"}.get(path.suffix, "image/jpeg")
    return FileResponse(path, media_type=media, filename=doc.filename,
                        content_disposition_type="inline")


@router.get("/documents/{doc_id}/pages/{page_no}/image", summary="Render one page as PNG",
            response_class=Response, responses={200: {"content": {"image/png": {}}}})
def page_image(doc_id: str, page_no: int, width: int = Query(1100, ge=200, le=2400),
               ctx: Ctx = Depends(tenant)):
    doc = owned(ctx, Document, doc_id, "Document")
    if doc.file_type not in ("pdf", "image"):
        raise HTTPException(400, "Only PDF and image documents have page images")
    path = Path(doc.stored_path)
    if not path.is_file():
        raise HTTPException(410, "File no longer stored")
    try:
        png = render_page(path, doc.file_type, page_no, width)
    except PageOutOfRange:
        raise HTTPException(404, "Page not found") from None
    except Exception as e:
        raise HTTPException(422, "Page could not be rendered") from e
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/documents/{doc_id}/reprocess", status_code=202, summary="Re-run a document")
def reprocess(doc_id: str, ctx: Ctx = Depends(tenant)):
    session = ctx.db
    doc = owned(ctx, Document, doc_id, "Document")
    ctx.require_edit(doc)
    if is_running(doc):
        raise HTTPException(409, "Document is already being processed")
    stuck = doc.status in BUSY  # e.g. its worker crashed: allow a manual restart
    doc.status = "queued"
    doc.job_id = new_job_id(doc.id)
    session.add(ProcessingEvent(document_id=doc.id, event="reprocess_requested",
                                detail={"was_stuck": True} if stuck else None, user_id=ctx.user_id))
    session.commit()
    enqueue_document(doc.id, doc.job_id)
    log.info("reprocess requested: document %s%s", doc.id, " (was stuck)" if stuck else "")
    return doc_summary(doc)


@router.post("/documents/reprocess-failed", status_code=202, summary="Re-run every failed document")
def reprocess_failed(ctx: Ctx = Depends(tenant)):
    ctx.require("member")
    session = ctx.db
    docs = [d for d in session.scalars(select(Document).where(Document.workspace_id == ctx.workspace_id,
                                                              Document.status == "failed"))
            if ctx.can_edit(d) and not is_running(d)]  # never two runs of one document at once
    for d in docs:
        d.status = "queued"
        d.job_id = new_job_id(d.id)
        session.add(ProcessingEvent(document_id=d.id, event="reprocess_requested", detail={"bulk": True},
                                    user_id=ctx.user_id))
    session.commit()
    for d in docs:
        enqueue_document(d.id, d.job_id)
    log.info("reprocess requested for %s failed document(s)", len(docs))
    return {"requeued": [d.id for d in docs]}


@router.get("/stats", summary="Dashboard counters", tags=["stats"])
def stats(ctx: Ctx = Depends(tenant)):
    session, ws = ctx.db, ctx.workspace_id
    by_status = dict(session.execute(select(Document.status, func.count()).where(Document.workspace_id == ws)
                                     .group_by(Document.status)).all())
    issues = dict(session.execute(select(ValidationIssue.code, func.count()).join(Invoice, ValidationIssue.invoice_id == Invoice.id)
                                  .where(Invoice.workspace_id == ws).group_by(ValidationIssue.code)).all())
    avg_ms = session.scalar(select(func.avg(Document.processing_ms)).where(
        Document.workspace_id == ws, Document.processing_ms.is_not(None)))
    invoices = select(func.count(Invoice.id)).where(Invoice.workspace_id == ws)
    failed = select(func.count(Document.id)).where(Document.workspace_id == ws, Document.status == "failed")
    if ctx.role == "member":  # members retry only what they uploaded (as reprocess-failed does)
        failed = failed.where(Document.uploaded_by == ctx.user_id)
    return {
        "failed_you_can_retry": 0 if ctx.role == "viewer" else session.scalar(failed),
        "documents": sum(by_status.values()), "documents_by_status": by_status,
        "invoices": session.scalar(invoices),
        "invoices_needing_review": session.scalar(invoices.where(Invoice.needs_review)),
        "issues_by_code": issues,
        "avg_processing_ms": round(avg_ms) if avg_ms else None,
    }
