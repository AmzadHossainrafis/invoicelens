"""Re-run validation + cross-checks for an invoice (after a manual correction)."""
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ..models import Document, Invoice, ValidationIssue
from .crosscheck import clear_cross_issues, crosscheck_invoice, norm_number, refresh_review_flags
from .rules import validate_invoice

CROSSCHECK_LOCK = 7_731_001  # pg advisory lock: one writer of cross-check issues at a time


def lock(session: Session) -> None:
    session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": CROSSCHECK_LOCK})


def _f(v):
    return None if v is None else float(v)


def invoice_to_dict(inv: Invoice) -> dict:
    raw = inv.raw_llm or {}
    d = {
        "invoice_number": inv.invoice_number, "invoice_date": inv.invoice_date,
        "supplier_name": inv.supplier_name, "customer_name": inv.customer_name,
        "subtotal": _f(inv.subtotal), "tax": _f(inv.tax), "total": _f(inv.total),
        "currency": inv.currency, "confidence": inv.confidence or {},
        "ungrounded_fields": raw.get("ungrounded_fields") or [],
        "min_ocr_confidence": raw.get("min_ocr_confidence"),
        "source": inv.source, "source_damaged": raw.get("source_damaged"),
        "image_quality": raw.get("image_quality") or [],
        "line_items": [{"description": li.description, "quantity": _f(li.quantity),
                        "unit_price": _f(li.unit_price), "amount": _f(li.amount)}
                       for li in inv.line_items],
    }
    if inv.invoice_date is None and raw.get("unparsed"):
        d["unparsed"] = raw["unparsed"]
    return d


def resync_doc_status(session: Session, doc_ids: set[str]) -> None:
    session.flush()
    for d in session.scalars(select(Document).where(Document.id.in_(doc_ids))):
        if d.status in ("completed", "needs_review") and d.invoices:
            d.status = "needs_review" if any(i.needs_review for i in d.invoices) else "completed"


def revalidate(session: Session, inv: Invoice) -> None:
    lock(session)
    inv.invoice_number_norm = norm_number(inv.invoice_number)
    for issue in list(inv.issues):
        if issue.related_invoice_id is None:
            session.delete(issue)
    touched = clear_cross_issues(session, [inv.id])
    session.flush()
    for i in validate_invoice(invoice_to_dict(inv)):
        session.add(ValidationIssue(invoice_id=inv.id, **i))
    session.flush()
    touched |= crosscheck_invoice(session, inv) | {inv.id}
    refresh_review_flags(session, touched)
    resync_doc_status(session, set(session.scalars(
        select(Invoice.document_id).where(Invoice.id.in_(touched)))))
