"""Search across everything processed.

mode=keyword   Postgres full-text search on page text + partial match on invoice fields/items
mode=semantic  Gemini embedding of the query, nearest invoices and pages by cosine similarity
mode=hybrid    both, merged with Reciprocal Rank Fusion (default)
"""
import logging

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import exists, func, literal_column, or_, select, text
from sqlalchemy.orm import Session

from ..ai.embeddings import embed_query
from ..auth import Ctx, tenant
from ..models import Document, DocumentPage, Invoice, LineItem
from .common import invoice_brief, require_api_key
from .invoices import _like

log = logging.getLogger("invoicelens.search")
router = APIRouter(dependencies=[Depends(require_api_key)], tags=["search"])
RRF_K = 60


def _invoice_hit(inv: Invoice, score: float) -> dict:
    return {"type": "invoice", "key": f"invoice:{inv.id}", "document_id": inv.document_id,
            "filename": inv.document.filename, "page_no": inv.page_start, "score": round(score, 4),
            "invoice": invoice_brief(inv),
            "snippet": f"{inv.invoice_number or '?'} · {inv.supplier_name or '?'} → "
                       f"{inv.customer_name or '?'} · {inv.total if inv.total is not None else '?'} {inv.currency or ''}"}


def _page_hit(p: DocumentPage, filename: str, score: float, snippet: str) -> dict:
    return {"type": "page", "key": f"page:{p.id}", "document_id": p.document_id,
            "filename": filename, "page_no": p.page_no, "label": p.label,
            "score": round(score, 4), "snippet": snippet}


def collapse_pages(hits: list[dict]) -> list[dict]:
    """Keep only the best page per document so one 1000-page PDF can't flood the results."""
    best: dict[str, dict] = {}
    out = []
    for h in hits:  # hits must already be sorted best-first
        if h["type"] != "page":
            out.append(h)
        elif h["document_id"] in best:
            best[h["document_id"]]["other_matching_pages"] += 1
        else:
            best[h["document_id"]] = h
            h["other_matching_pages"] = 0
            out.append(h)
    return out


def keyword_search(session: Session, workspace_id: str, q: str, k: int) -> list[dict]:
    hits = []
    like = _like(q)
    invs = session.scalars(select(Invoice).where(Invoice.workspace_id == workspace_id, or_(
        Invoice.invoice_number.ilike(like), Invoice.supplier_name.ilike(like),
        Invoice.customer_name.ilike(like),
        exists().where(LineItem.invoice_id == Invoice.id, LineItem.description.ilike(like)),
    )).order_by(Invoice.created_at.desc()).limit(k)).all()
    hits += [_invoice_hit(i, 1.0) for i in invs]

    tsq = func.websearch_to_tsquery("simple", q)
    tsv = literal_column("document_pages.tsv")
    ranked = (select(DocumentPage.id, func.ts_rank(tsv, tsq).label("rank"))
              .join(Document)  # documents that aren't invoices stay out of the results
              .where(DocumentPage.workspace_id == workspace_id, Document.status != "not_invoice",
                     tsv.op("@@")(tsq))
              .order_by(literal_column("rank").desc()).limit(k * 5).subquery())
    rows = session.execute(
        select(DocumentPage, Document.filename, ranked.c.rank,
               func.ts_headline("simple", DocumentPage.text, tsq,
                                "MaxFragments=2,MaxWords=18,MinWords=6,StartSel=«,StopSel=»"))
        .join(ranked, ranked.c.id == DocumentPage.id).join(Document)
        .order_by(ranked.c.rank.desc())).all()
    hits += [_page_hit(p, fn, float(r), snip) for p, fn, r, snip in rows]
    return collapse_pages(hits)


def semantic_search(session: Session, workspace_id: str, q: str, k: int) -> list[dict]:
    vec = embed_query(q)
    hits = []
    # The HNSW index finds the nearest vectors first and filters by workspace after: without an
    # iterative scan, a small workspace in a large database would get few or no results.
    session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    dist = Invoice.embedding.cosine_distance(vec)
    for inv, d in session.execute(select(Invoice, dist).where(Invoice.workspace_id == workspace_id,
                                                              Invoice.embedding.is_not(None))
                                  .order_by(dist).limit(k)).all():
        if d == d:  # NaN for a zero vector: no meaningful similarity
            hits.append(_invoice_hit(inv, 1 - d))
    pdist = DocumentPage.embedding.cosine_distance(vec)
    for p, fn, d in session.execute(select(DocumentPage, Document.filename, pdist).join(Document)
                                    .where(DocumentPage.workspace_id == workspace_id,
                                           DocumentPage.embedding.is_not(None))
                                    .order_by(pdist).limit(k * 5)).all():
        if d != d:
            continue
        hits.append(_page_hit(p, fn, 1 - d, " ".join(p.text.split())[:240]))
    return collapse_pages(sorted(hits, key=lambda h: -h["score"]))


def rrf(*lists: list[dict]) -> list[dict]:
    scores, best = {}, {}
    for hits in lists:
        for kind in ("invoice", "page"):  # rank invoices and pages separately within a list
            for rank, h in enumerate(x for x in hits if x["type"] == kind):
                scores[h["key"]] = scores.get(h["key"], 0) + 1 / (RRF_K + rank + 1)
                best.setdefault(h["key"], h)
    out = [{**best[key], "score": round(s, 4)} for key, s in scores.items()]
    return sorted(out, key=lambda h: -h["score"])


@router.get("/search", summary="Keyword, semantic or hybrid search")
def search(q: str = Query(..., min_length=1, max_length=500),
           mode: Literal["keyword", "semantic", "hybrid"] = "hybrid",
           limit: int = Query(20, ge=1, le=100), ctx: Ctx = Depends(tenant)):
    session, ws = ctx.db, ctx.workspace_id
    warning = None
    if mode == "keyword":
        hits = keyword_search(session, ws, q, limit)
    elif mode == "semantic":
        try:
            hits = semantic_search(session, ws, q, limit)
        except Exception as e:
            log.warning("semantic search failed", exc_info=True)
            raise HTTPException(503, "Semantic search failed") from e
    else:
        kw = keyword_search(session, ws, q, limit)
        try:
            hits = rrf(kw, semantic_search(session, ws, q, limit))
        except Exception as e:
            log.warning("semantic part of hybrid search failed", exc_info=True)
            hits, warning = kw, "Semantic search failed; showing keyword results only"
    for h in hits:
        h.pop("key", None)
    return {"query": q, "mode": mode, "warning": warning, "results": hits[:limit]}
