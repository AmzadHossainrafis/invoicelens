from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def init_db() -> None:
    from . import models  # noqa: F401  register tables

    with engine.begin() as conn:
        # serialize schema setup: api + workers start at the same time
        conn.execute(text("SELECT pg_advisory_xact_lock(7731000)"))
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        Base.metadata.create_all(conn)
        for stmt in SEARCH_INDEXES:
            conn.execute(text(stmt))


SEARCH_INDEXES = [
    # columns added after the first release (create_all doesn't alter existing tables)
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS job_id varchar(80)",
    "ALTER TABLE document_pages ADD COLUMN IF NOT EXISTS quality json",
    # full-text search over extracted text
    """ALTER TABLE document_pages ADD COLUMN IF NOT EXISTS tsv tsvector
       GENERATED ALWAYS AS (to_tsvector('simple', coalesce(text, ''))) STORED""",
    "CREATE INDEX IF NOT EXISTS ix_pages_tsv ON document_pages USING gin (tsv)",
    # fast fuzzy / partial matching on names and numbers (ILIKE '%acme%')
    "CREATE INDEX IF NOT EXISTS ix_inv_supplier_trgm ON invoices USING gin (supplier_name gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_inv_customer_trgm ON invoices USING gin (customer_name gin_trgm_ops)",
    "CREATE INDEX IF NOT EXISTS ix_inv_number_trgm ON invoices USING gin (invoice_number gin_trgm_ops)",
    # approximate nearest-neighbour vector search
    "CREATE INDEX IF NOT EXISTS ix_inv_embedding ON invoices USING hnsw (embedding vector_cosine_ops)",
    "CREATE INDEX IF NOT EXISTS ix_pages_embedding ON document_pages USING hnsw (embedding vector_cosine_ops)",
]


def get_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
