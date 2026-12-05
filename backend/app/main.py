import hashlib
import secrets
import uuid
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .db import get_session, init_db
from .extraction import ExtractionError, detect_type
from .models import Document, Invoice, ProcessingEvent
from .tasks import enqueue_document

ALLOWED_EXT = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".xlsx", ".xls", ".csv"}
CHUNK = 1024 * 1024

app = FastAPI(title="InvoiceLens API", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000"],
                   allow_methods=["*"], allow_headers=["*"])


@app.on_event("startup")
def _startup() -> None:
    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
    init_db()


def require_api_key(x_api_key: str = Header(default="")) -> None:
    if not secrets.compare_digest(x_api_key, settings.api_key):
        raise HTTPException(401, "Invalid or missing API key")


@app.get("/health")
def health():
    return {"status": "ok"}


def _doc_summary(d: Document) -> dict:
    return {"id": d.id, "filename": d.filename, "file_type": d.file_type, "status": d.status,
            "error": d.error, "page_count": d.page_count, "attempts": d.attempts,
            "processing_ms": d.processing_ms, "size_bytes": d.size_bytes,
            "created_at": d.created_at, "updated_at": d.updated_at}


async def _save_upload(f: UploadFile) -> tuple[Path, int, str]:
    """Stream to disk under a random name; enforce size limit; hash for duplicate detection."""
    dest = Path(settings.upload_dir) / f"{uuid.uuid4()}{Path(f.filename or '').suffix.lower()}"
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


@app.post("/documents", dependencies=[Depends(require_api_key)], status_code=202)
async def upload_documents(files: list[UploadFile], session: Session = Depends(get_session)):
    results = []
    for f in files:
        name = Path(f.filename or "upload").name
        if Path(name).suffix.lower() not in ALLOWED_EXT:
            results.append({"filename": name, "error": "Unsupported file extension"})
            continue
        dest, size, sha = await _save_upload(f)
        try:
            kind = detect_type(dest)
        except ExtractionError as e:
            dest.unlink(missing_ok=True)
            results.append({"filename": name,
                            "error": str(e).replace(dest.name, name)})
            continue
        dup = session.scalar(select(Document.id).where(Document.sha256 == sha))
        doc = Document(filename=name, stored_path=str(dest), file_type=kind,
                       size_bytes=size, sha256=sha)
        session.add(doc)
        session.flush()
        session.add(ProcessingEvent(document_id=doc.id, event="uploaded",
                                    detail={"duplicate_of": dup} if dup else None))
        session.commit()
        enqueue_document(doc.id)
        results.append({**_doc_summary(doc), "duplicate_file_of": dup})
    return {"documents": results}


@app.get("/documents", dependencies=[Depends(require_api_key)])
def list_documents(status: str | None = None, limit: int = 50, offset: int = 0,
                   session: Session = Depends(get_session)):
    q = select(Document).order_by(Document.created_at.desc()).limit(min(limit, 200)).offset(offset)
    if status:
        q = q.where(Document.status == status)
    return {"documents": [_doc_summary(d) for d in session.scalars(q)]}


def _num(v):
    return None if v is None else float(v)


def invoice_out(i: Invoice) -> dict:
    return {
        "id": i.id, "document_id": i.document_id, "page_start": i.page_start,
        "page_end": i.page_end, "invoice_number": i.invoice_number,
        "invoice_date": i.invoice_date, "supplier_name": i.supplier_name,
        "customer_name": i.customer_name, "subtotal": _num(i.subtotal), "tax": _num(i.tax),
        "total": _num(i.total), "currency": i.currency, "confidence": i.confidence,
        "source": i.source, "needs_review": i.needs_review, "corrected": i.corrected,
        "line_items": [{"description": li.description, "quantity": _num(li.quantity),
                        "unit_price": _num(li.unit_price), "amount": _num(li.amount)}
                       for li in i.line_items],
        "issues": [{"code": v.code, "field": v.field, "severity": v.severity,
                    "message": v.message, "related_invoice_id": v.related_invoice_id}
                   for v in i.issues],
    }


def _get_doc(session: Session, doc_id: str) -> Document:
    doc = session.get(Document, doc_id)
    if not doc:
        raise HTTPException(404, "Document not found")
    return doc


@app.get("/documents/{doc_id}", dependencies=[Depends(require_api_key)])
def get_document(doc_id: str, include_text: bool = False, session: Session = Depends(get_session)):
    doc = _get_doc(session, doc_id)
    out = _doc_summary(doc)
    out["pages"] = [{"page_no": p.page_no, "label": p.label, "method": p.method,
                     "ocr_confidence": p.ocr_confidence,
                     **({"text": p.text, "tables": p.tables} if include_text else {})}
                    for p in doc.pages]
    out["invoices"] = [invoice_out(i) for i in doc.invoices]
    out["events"] = [{"event": e.event, "detail": e.detail, "at": e.created_at} for e in doc.events]
    return out


@app.post("/documents/{doc_id}/reprocess", dependencies=[Depends(require_api_key)], status_code=202)
def reprocess(doc_id: str, session: Session = Depends(get_session)):
    doc = _get_doc(session, doc_id)
    if doc.status in {"queued", "processing", "extracting_fields"}:
        raise HTTPException(409, "Document is already being processed")
    doc.status = "queued"
    session.add(ProcessingEvent(document_id=doc.id, event="reprocess_requested"))
    session.commit()
    enqueue_document(doc.id)
    return _doc_summary(doc)
