"""Gemini embeddings for semantic search (768 dims, cosine distance)."""
import random
import time

from ..config import settings
from .llm import LLMError, client

DIM = 768
BATCH = 100
MAX_CHARS = 8000


def embed_texts(texts: list[str], task: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]:
    """task: RETRIEVAL_DOCUMENT when indexing, RETRIEVAL_QUERY for search queries."""
    from google.genai import errors, types

    cfg = types.EmbedContentConfig(task_type=task, output_dimensionality=DIM)
    out: list[list[float]] = []
    for i in range(0, len(texts), BATCH):
        batch = [t[:MAX_CHARS] or " " for t in texts[i:i + BATCH]]
        for attempt in range(5):
            try:
                r = client().models.embed_content(model=settings.gemini_embed_model,
                                                  contents=batch, config=cfg)
                out += [e.values for e in r.embeddings]
                break
            except errors.APIError as e:
                if getattr(e, "code", None) in (429, 500, 503) and attempt < 4:
                    time.sleep(min(60, 2 ** attempt * 4) + random.random())
                    continue
                raise LLMError(f"Embedding error: {e}") from e
    return out


def embed_query(q: str) -> list[float]:
    return embed_texts([q], task="RETRIEVAL_QUERY")[0]


def invoice_summary(inv) -> str:
    """Text that represents an invoice for semantic search."""
    items = "; ".join(li.description for li in inv.line_items if li.description)
    return (f"Invoice {inv.invoice_number or ''} dated {inv.invoice_date or 'unknown'} "
            f"from supplier {inv.supplier_name or 'unknown'} to customer {inv.customer_name or 'unknown'}. "
            f"Total {inv.total if inv.total is not None else 'unknown'} {inv.currency or ''}. "
            f"Items: {items}")
