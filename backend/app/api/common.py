import secrets

from fastapi import Header, HTTPException
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Document, Invoice


def require_api_key(x_api_key: str = Header(default="")) -> None:
    if not secrets.compare_digest(x_api_key.encode(), settings.api_key.encode()):
        raise HTTPException(401, "Invalid or missing API key")


def num(v):
    return None if v is None else float(v)


def doc_summary(d: Document) -> dict:
    return {"id": d.id, "filename": d.filename, "file_type": d.file_type, "status": d.status,
            "error": d.error, "page_count": d.page_count, "attempts": d.attempts,
            "processing_ms": d.processing_ms, "size_bytes": d.size_bytes,
            "created_at": d.created_at, "updated_at": d.updated_at}


def invoice_brief(i: Invoice) -> dict:
    return {"id": i.id, "document_id": i.document_id, "invoice_number": i.invoice_number,
            "invoice_date": i.invoice_date, "supplier_name": i.supplier_name,
            "customer_name": i.customer_name, "total": num(i.total), "currency": i.currency,
            "needs_review": i.needs_review, "approved": i.approved, "corrected": i.corrected}


def invoice_out(i: Invoice) -> dict:
    return {
        **invoice_brief(i),
        "page_start": i.page_start, "page_end": i.page_end,
        "subtotal": num(i.subtotal), "tax": num(i.tax),
        "confidence": i.confidence, "source": i.source,
        "line_items": [{"description": li.description, "quantity": num(li.quantity),
                        "unit_price": num(li.unit_price), "amount": num(li.amount)}
                       for li in i.line_items],
        "issues": [{"code": v.code, "field": v.field, "severity": v.severity,
                    "message": v.message, "related_invoice_id": v.related_invoice_id}
                   for v in sorted(i.issues, key=lambda v: ("error", "warning", "info").index(v.severity))],
    }


def get_or_404(session: Session, model, obj_id: str, what: str):
    obj = session.get(model, obj_id)
    if obj is None:
        raise HTTPException(404, f"{what} not found")
    return obj
