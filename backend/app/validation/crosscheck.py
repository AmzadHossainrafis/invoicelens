"""Cross-document checks: duplicates and PDF↔PDF / PDF↔Excel verification.

Invoices are matched by normalized invoice number (plus supplier when both are known), only
within one workspace: another tenant's invoices are never compared, named or linked.
- Same invoice twice in one file, or in two PDFs/images  -> DUPLICATE_INVOICE (error: risk of
  paying twice) when values agree, CROSS_MISMATCH (error) when they differ.
- Invoice vs spreadsheet/ledger row -> CROSS_VERIFIED (info) when values agree,
  CROSS_MISMATCH (error) when they differ.
"""
import re

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import Invoice, ValidationIssue
from .rules import _close, _fmt

COMPARE_AMOUNTS = ("subtotal", "tax", "total")


def norm_number(s: str | None) -> str | None:
    if not s:
        return None
    n = re.sub(r"[^0-9a-z]", "", s.lower())
    return n or None


def _tokens(s: str | None) -> set[str]:
    stop = {"ltd", "limited", "inc", "llc", "co", "company", "corp", "plc", "the", "and"}
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if w not in stop}


def same_party(a: str | None, b: str | None) -> bool | None:
    """True/False when both known; None when we can't tell."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return None
    return len(ta & tb) / min(len(ta), len(tb)) >= 0.5


def _f(v):
    return None if v is None else float(v)


def compare(a: Invoice, b: Invoice) -> list[str]:
    """Human-readable differences between two invoices (empty = they agree)."""
    diffs = []
    for f in COMPARE_AMOUNTS:
        va, vb = _f(getattr(a, f)), _f(getattr(b, f))
        if va is not None and vb is not None and not _close(va, vb):
            diffs.append(f"{f} {_fmt(va)} here, {_fmt(vb)} there")
    for f in ("invoice_date", "currency"):
        va, vb = getattr(a, f), getattr(b, f)
        if va and vb and va != vb:
            diffs.append(f"{f.replace('_', ' ')} {va} here, {vb} there")
    if same_party(a.customer_name, b.customer_name) is False:
        diffs.append(f"customer '{a.customer_name}' here, '{b.customer_name}' there")
    return diffs


def _where(inv: Invoice) -> str:
    doc = inv.document
    loc = (f"sheet {inv.page_start}" if doc.file_type in ("xlsx", "xls", "csv")
           else f"page {inv.page_start}")
    return f"{doc.filename} ({loc})"


def _add(session, inv: Invoice, other: Invoice, code: str, severity: str, msg: str) -> None:
    session.add(ValidationIssue(invoice_id=inv.id, related_invoice_id=other.id, code=code,
                                field=None, severity=severity, message=msg))


def _is_sheet(inv: Invoice) -> bool:
    return inv.document.file_type in ("xlsx", "xls", "csv")


def crosscheck_invoice(session: Session, inv: Invoice, skip: set[str] = frozenset()) -> set[str]:
    """Compare one invoice with every other one sharing its number. Returns touched ids.

    Each comparison records the issue on both invoices, so `skip` names invoices already
    checked against this one (in the same save), which would otherwise record every pair twice."""
    if not inv.invoice_number_norm:
        return set()
    others = session.scalars(select(Invoice).where(
        Invoice.workspace_id.is_not_distinct_from(inv.workspace_id),
        Invoice.invoice_number_norm == inv.invoice_number_norm, Invoice.id != inv.id)).all()
    touched = set()
    for other in others:
        if other.id in skip:
            continue
        if same_party(inv.supplier_name, other.supplier_name) is False:
            continue  # different suppliers can reuse the same number
        diffs = compare(inv, other)
        sheet_pair = _is_sheet(inv) != _is_sheet(other)
        kind = "PDF↔Excel" if sheet_pair else ("Excel↔Excel" if _is_sheet(inv) else "PDF↔PDF")
        same_doc = inv.document_id == other.document_id

        if diffs:
            code, sev = "CROSS_MISMATCH", "error"
            # values are described from each invoice's own point of view ("here" vs "there")
            msg = lambda o: (f"{kind} mismatch — differs from {_where(o)}: "  # noqa: E731
                             + "; ".join(compare(other if o is inv else inv, o)))
        elif sheet_pair:
            code, sev = "CROSS_VERIFIED", "info"
            msg = lambda o: f"{kind} verified: matches {_where(o)}"  # noqa: E731
        else:
            code, sev = "DUPLICATE_INVOICE", "error"
            where = "in the same file" if same_doc else "in another document"
            msg = lambda o: f"Duplicate invoice {where}: {_where(o)}"  # noqa: E731

        _add(session, inv, other, code, sev, msg(other))
        _add(session, other, inv, code, sev, msg(inv))
        touched |= {inv.id, other.id}
    return touched


def clear_cross_issues(session: Session, invoice_ids: list[str]) -> set[str]:
    """Remove cross issues pointing at invoices that are about to be replaced."""
    if not invoice_ids:
        return set()
    rows = session.scalars(select(ValidationIssue).where(or_(
        ValidationIssue.related_invoice_id.in_(invoice_ids),
        ValidationIssue.invoice_id.in_(invoice_ids)),
        ValidationIssue.related_invoice_id.is_not(None))).all()
    touched = {r.invoice_id for r in rows} - set(invoice_ids)
    for r in rows:
        session.delete(r)
    return touched


def refresh_review_flags(session: Session, invoice_ids: set[str]) -> None:
    session.flush()
    for inv in session.scalars(select(Invoice).where(Invoice.id.in_(invoice_ids))):
        session.refresh(inv, ["issues"])
        inv.needs_review = not inv.approved and any(i.severity == "error" for i in inv.issues)
