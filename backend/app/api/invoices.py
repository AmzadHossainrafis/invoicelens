import logging
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import asc, desc, exists, func, or_, select

from ..ai.embeddings import embed_texts, invoice_summary
from ..ai.normalize import parse_currency, parse_date
from ..auth import Ctx, tenant
from ..models import Document, Invoice, LineItem, ProcessingEvent, ValidationIssue
from ..validation.crosscheck import refresh_review_flags
from ..validation.service import resync_doc_status, revalidate
from .common import events_out, invoice_brief, invoice_out, num, owned, require_api_key

router = APIRouter(dependencies=[Depends(require_api_key)], tags=["invoices"])
log = logging.getLogger("invoicelens.invoices")

SORTS = {"date": Invoice.invoice_date, "total": Invoice.total, "created": Invoice.created_at,
         "supplier": Invoice.supplier_name, "number": Invoice.invoice_number}


def _like(s: str) -> str:
    return "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@router.get("/invoices", summary="Filter invoices (keyword filters)")
def list_invoices(
    q: str | None = Query(None, description="Matches invoice number, supplier or customer"),
    supplier: str | None = None, customer: str | None = None, currency: str | None = None,
    needs_review: bool | None = None, approved: bool | None = None, corrected: bool | None = None,
    date_from: date | None = None, date_to: date | None = None,
    min_total: float | None = None, max_total: float | None = None,
    issue_code: str | None = Query(None, description="e.g. TOTAL_MISMATCH, DUPLICATE_INVOICE"),
    document_id: str | None = None, file_type: str | None = None,
    sort: str = Query("-created", description="date,total,created,supplier,number; prefix - for desc"),
    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
    ctx: Ctx = Depends(tenant),
):
    session = ctx.db
    query = select(Invoice).join(Document).where(Invoice.workspace_id == ctx.workspace_id)
    if q:
        query = query.where(or_(Invoice.invoice_number.ilike(_like(q)),
                                Invoice.supplier_name.ilike(_like(q)),
                                Invoice.customer_name.ilike(_like(q))))
    if supplier:
        query = query.where(Invoice.supplier_name.ilike(_like(supplier)))
    if customer:
        query = query.where(Invoice.customer_name.ilike(_like(customer)))
    if currency:
        query = query.where(Invoice.currency == currency.upper())
    for col, val in ((Invoice.needs_review, needs_review), (Invoice.approved, approved),
                     (Invoice.corrected, corrected)):
        if val is not None:
            query = query.where(col.is_(val))
    if date_from:
        query = query.where(Invoice.invoice_date >= date_from.isoformat())
    if date_to:
        query = query.where(Invoice.invoice_date <= date_to.isoformat())
    if min_total is not None:
        query = query.where(Invoice.total >= min_total)
    if max_total is not None:
        query = query.where(Invoice.total <= max_total)
    if issue_code:
        query = query.where(exists().where(ValidationIssue.invoice_id == Invoice.id,
                                           ValidationIssue.code == issue_code.upper()))
    if document_id:
        query = query.where(Invoice.document_id == document_id)
    if file_type:
        query = query.where(Document.file_type == file_type)

    key = sort.lstrip("-")
    if key not in SORTS:
        raise HTTPException(422, f"sort must be one of {sorted(SORTS)}")
    order = (desc if sort.startswith("-") else asc)(SORTS[key]).nulls_last()

    total = session.scalar(select(func.count()).select_from(query.subquery()))
    rows = session.scalars(query.order_by(order, Invoice.id).limit(limit).offset(offset)).all()
    return {"total": total, "invoices": [
        {**invoice_brief(i), "filename": i.document.filename,
         "issue_count": sum(1 for v in i.issues if v.severity != "info")} for i in rows]}


@router.get("/invoices/{invoice_id}", summary="Invoice with line items, issues and history")
def get_invoice(invoice_id: str, ctx: Ctx = Depends(tenant)):
    inv = owned(ctx, Invoice, invoice_id, "Invoice")
    history = events_out(ctx, [e for e in inv.document.events if e.event in ("correction", "approval")
                               and (e.detail or {}).get("invoice_id") == inv.id])
    return {**invoice_out(inv), "filename": inv.document.filename,
            "file_type": inv.document.file_type, "can_edit": ctx.can_edit(inv.document), "history": history}


# Finite and within what the NUMERIC(18, 2/4) columns hold: NaN, Infinity or 1e400 used to be
# accepted and then fail as a 500 when stored or serialized.
MAX_AMOUNT = 1e12
Amount = Annotated[float, Field(allow_inf_nan=False, ge=-MAX_AMOUNT, le=MAX_AMOUNT)]


class LineItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str | None = Field(None, max_length=2000)
    quantity: Amount | None = None
    unit_price: Amount | None = None
    amount: Amount | None = None


class InvoicePatch(BaseModel):
    """Only the fields you send are changed. Send null to clear a field."""
    model_config = ConfigDict(extra="forbid")
    invoice_number: str | None = Field(None, max_length=128)
    invoice_date: str | None = Field(None, description="YYYY-MM-DD")
    supplier_name: str | None = Field(None, max_length=512)
    customer_name: str | None = Field(None, max_length=512)
    subtotal: Amount | None = None
    tax: Amount | None = None
    total: Amount | None = None
    currency: str | None = Field(None, description="ISO 4217, e.g. USD")
    line_items: list[LineItemIn] | None = Field(None, max_length=1000)
    approved: bool | None = Field(None, description="Reviewer sign-off despite remaining issues")
    note: str | None = Field(None, max_length=1000)


FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name",
          "subtotal", "tax", "total", "currency"]


def _clean(field: str, value):
    if value is None:
        return None
    if field == "invoice_date":
        d = parse_date(value)
        if d is None or d != str(value).strip()[:10]:
            raise HTTPException(422, "invoice_date must be YYYY-MM-DD")
        return d
    if field == "currency":
        c = parse_currency(value)
        if c is None:
            raise HTTPException(422, "currency must be a 3-letter ISO code")
        return c
    if isinstance(value, str):
        return value.strip() or None
    return round(value, 2)


def _jsonable(v):
    return num(v) if v is not None and not isinstance(v, str) else v


@router.patch("/invoices/{invoice_id}", summary="Manually correct values and/or approve")
def correct_invoice(invoice_id: str, patch: InvoicePatch, ctx: Ctx = Depends(tenant)):
    session = ctx.db
    inv = owned(ctx, Invoice, invoice_id, "Invoice")
    ctx.require_edit(inv.document)
    sent = patch.model_fields_set
    changes = {}
    conf = dict(inv.confidence or {})
    raw = dict(inv.raw_llm or {})
    ungrounded = set(raw.get("ungrounded_fields") or [])

    for f in FIELDS:
        if f not in sent:
            continue
        new, old = _clean(f, getattr(patch, f)), getattr(inv, f)
        if _jsonable(old) != new:
            setattr(inv, f, new)
            changes[f] = [_jsonable(old), new]
        conf[f] = 1.0 if new is not None else 0.0  # a human confirmed this value
        ungrounded.discard(f)
        if f == "invoice_date":
            raw.pop("unparsed", None)

    if "line_items" in sent and patch.line_items is not None:
        old_n = len(inv.line_items)
        inv.line_items = [LineItem(position=i, **li.model_dump())
                          for i, li in enumerate(patch.line_items, 1)]
        changes["line_items"] = [f"{old_n} items", f"{len(patch.line_items)} items"]

    if changes:
        inv.corrected = True
        inv.confidence = conf
        raw["ungrounded_fields"] = sorted(ungrounded)
        inv.raw_llm = raw
        session.add(ProcessingEvent(document_id=inv.document_id, event="correction",
                                    detail={"invoice_id": inv.id, "changes": changes, "note": patch.note},
                                    user_id=ctx.user_id))
        # field names only: the old and new values stay in the processing history
        log.info("invoice %s corrected: %s", inv.id, ", ".join(sorted(changes)))
        session.flush()
        session.refresh(inv, ["line_items"])
        revalidate(session, inv)

    if "approved" in sent and patch.approved is not None and patch.approved != inv.approved:
        inv.approved = patch.approved
        session.add(ProcessingEvent(document_id=inv.document_id, event="approval",
                                    detail={"invoice_id": inv.id, "approved": patch.approved,
                                            "note": patch.note}, user_id=ctx.user_id))
        refresh_review_flags(session, {inv.id})
        resync_doc_status(session, {inv.document_id})

    session.commit()
    if changes:
        try:  # keep semantic search in sync; failure is non-fatal
            inv.embedding = embed_texts([invoice_summary(inv)])[0]
        except Exception:  # noqa: BLE001  drop the stale vector; the maintenance backfill redoes it
            inv.embedding = None
        session.commit()
    session.refresh(inv)
    return {**invoice_out(inv), "can_edit": True, "changes": changes}
