"""Gemini embeddings for semantic search (768 dims, cosine distance)."""
import random
import time

from ..config import settings
from ..metrics import count, count_tokens
from .llm import LLMError, client

DIM = 768
BATCH = 100
MAX_CHARS = 8000
# After a quota error (429) all processes stop calling the embedding API for a while, so an
# exhausted quota costs each document nothing instead of a minute of backoff. The key lives in
# Redis because RQ runs every job in a fresh forked process. Missed embeddings are filled in
# later by the maintenance loop (backfill_embeddings).
COOLDOWN_KEY = "invoicelens:embed:cooldown"
COOLDOWN_S = 300


class EmbeddingUnavailable(LLMError):
    pass


def _redis():
    from ..jobs import redis_conn
    return redis_conn()


def cooldown_active() -> bool:
    try:
        return bool(_redis().exists(COOLDOWN_KEY))
    except Exception:  # noqa: BLE001  no Redis: behave as before
        return False


def _start_cooldown() -> None:
    try:
        _redis().set(COOLDOWN_KEY, "1", ex=COOLDOWN_S)
    except Exception:  # noqa: BLE001
        pass


def embed_texts(texts: list[str], task: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]:
    """task: RETRIEVAL_DOCUMENT when indexing, RETRIEVAL_QUERY for search queries."""
    from google.genai import errors, types

    if cooldown_active():
        raise EmbeddingUnavailable("Embedding quota exhausted; will retry later")
    cfg = types.EmbedContentConfig(task_type=task, output_dimensionality=DIM)
    out: list[list[float]] = []
    for i in range(0, len(texts), BATCH):
        batch = [t[:MAX_CHARS] or " " for t in texts[i:i + BATCH]]
        for attempt in range(5):
            try:
                r = client().models.embed_content(model=settings.gemini_embed_model,
                                                  contents=batch, config=cfg)
                out += [e.values for e in r.embeddings]
                count_tokens("gemini", "embed", settings.gemini_embed_model, _embed_usage(r))
                count("gemini_requests", kind="embed", outcome="ok")
                break
            except errors.APIError as e:
                code = getattr(e, "code", None)
                count("gemini_requests", kind="embed", outcome="rate_limited" if code == 429 else "api_error")
                if code == 429:
                    if attempt == 0:  # a per-minute limit often clears in seconds: one quick retry
                        time.sleep(3 + random.random())
                        continue
                    _start_cooldown()
                    raise EmbeddingUnavailable("Embedding quota exhausted (429); will retry later") from e
                if code in (500, 503) and attempt < 4:
                    time.sleep(min(30, 2 ** attempt * 2) + random.random())
                    continue
                raise LLMError(f"Embedding error: {e}") from e
    return out


def _embed_usage(r):
    """Input tokens of an embedding call: the response total if the API sends one, else the sum
    of the per-text counts. Neither is always sent; then nothing is counted."""
    if (u := getattr(r, "usage_metadata", None)) and u.prompt_token_count:
        return u
    per_text = [s.token_count for e in r.embeddings or [] if (s := getattr(e, "statistics", None)) and s.token_count]
    return {"input": sum(per_text)} if per_text else None


def embed_query(q: str) -> list[float]:
    return embed_texts([q], task="RETRIEVAL_QUERY")[0]


def invoice_summary(inv) -> str:
    """Text that represents an invoice for semantic search."""
    items = "; ".join(li.description for li in inv.line_items if li.description)
    return (f"Invoice {inv.invoice_number or ''} dated {inv.invoice_date or 'unknown'} "
            f"from supplier {inv.supplier_name or 'unknown'} to customer {inv.customer_name or 'unknown'}. "
            f"Total {inv.total if inv.total is not None else 'unknown'} {inv.currency or ''}. "
            f"Items: {items}")
