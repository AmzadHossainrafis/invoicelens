from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True)
# System sessions (workers, maintenance, auth lookups) run as the connecting role, which owns the
# tables and so is not subject to row-level security. Requests from users use tenant_session().
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

TENANT_ROLE = "invoicelens_tenant"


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
        for stmt in SEARCH_INDEXES + ACCOUNT_MIGRATIONS + ROW_LEVEL_SECURITY:
            conn.execute(text(stmt))


SEARCH_INDEXES = [
    # columns added after the first release (create_all doesn't alter existing tables)
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS job_id varchar(80)",
    "ALTER TABLE document_pages ADD COLUMN IF NOT EXISTS quality json",
    "ALTER TABLE documents ADD COLUMN IF NOT EXISTS document_type varchar(32)",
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

# accounts and workspaces, added to a database created before them
_WS_FK = "varchar(36) REFERENCES workspaces(id) ON DELETE CASCADE"
_USER_FK = "varchar(36) REFERENCES users(id) ON DELETE SET NULL"
ACCOUNT_MIGRATIONS = [
    f"ALTER TABLE documents ADD COLUMN IF NOT EXISTS workspace_id {_WS_FK}",
    f"ALTER TABLE documents ADD COLUMN IF NOT EXISTS uploaded_by {_USER_FK}",
    f"ALTER TABLE document_pages ADD COLUMN IF NOT EXISTS workspace_id {_WS_FK}",
    f"ALTER TABLE invoices ADD COLUMN IF NOT EXISTS workspace_id {_WS_FK}",
    f"ALTER TABLE processing_events ADD COLUMN IF NOT EXISTS user_id {_USER_FK}",
    "CREATE INDEX IF NOT EXISTS ix_documents_workspace_id ON documents (workspace_id)",
    "CREATE INDEX IF NOT EXISTS ix_document_pages_workspace_id ON document_pages (workspace_id)",
    "CREATE INDEX IF NOT EXISTS ix_invoices_workspace_id ON invoices (workspace_id)",
    # duplicate and cross-document checks look invoices up by number within one workspace
    "CREATE INDEX IF NOT EXISTS ix_inv_ws_number ON invoices (workspace_id, invoice_number_norm)",
    "CREATE INDEX IF NOT EXISTS ix_doc_ws_sha ON documents (workspace_id, sha256)",
]

# Row-level security: a second guard behind the workspace filter in every query. Requests from
# users switch to TENANT_ROLE for each transaction (tenant_session), and that role only sees rows
# of the workspace named in app.workspace_id. The tables' owner is not subject to RLS (it is not
# FORCEd), so workers and maintenance, which process every workspace, are unaffected.
_DIRECT = "workspace_id = current_setting('app.workspace_id', true)"
_POLICIES = {
    "documents": _DIRECT,
    "document_pages": _DIRECT,
    "invoices": _DIRECT,
    # child rows: visible when their parent is (the subquery is itself filtered by RLS)
    "line_items": "EXISTS (SELECT 1 FROM invoices i WHERE i.id = line_items.invoice_id)",
    "validation_issues": "EXISTS (SELECT 1 FROM invoices i WHERE i.id = validation_issues.invoice_id)",
    "processing_events": "EXISTS (SELECT 1 FROM documents d WHERE d.id = processing_events.document_id)",
}
ROW_LEVEL_SECURITY = [
    f"""DO $$ BEGIN
          CREATE ROLE {TENANT_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS;
        EXCEPTION WHEN duplicate_object THEN NULL; END $$""",
    f"GRANT {TENANT_ROLE} TO CURRENT_USER",  # needed for SET ROLE where the owner is not a superuser
    f"GRANT USAGE ON SCHEMA public TO {TENANT_ROLE}",
    f"GRANT SELECT, INSERT, UPDATE, DELETE ON {', '.join(_POLICIES)} TO {TENANT_ROLE}",
    f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {TENANT_ROLE}",
    # no grants on users, workspaces, memberships or auth_sessions: the tenant role can't read them
] + [stmt for table, rule in _POLICIES.items() for stmt in (
    f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
    f"DROP POLICY IF EXISTS tenant_isolation ON {table}",
    f"CREATE POLICY tenant_isolation ON {table} TO {TENANT_ROLE} USING ({rule}) WITH CHECK ({rule})",
)]


@event.listens_for(Session, "after_begin")
def _enter_tenant(session: Session, _transaction, connection) -> None:
    """Every transaction of a tenant session runs as TENANT_ROLE, scoped to one workspace.
    SET LOCAL ends with the transaction, so a pooled connection never carries it to the next user."""
    workspace_id = session.info.get("workspace_id")
    if workspace_id:
        connection.execute(text("SELECT set_config('app.workspace_id', :w, true)"), {"w": workspace_id})
        connection.exec_driver_sql(f"SET LOCAL ROLE {TENANT_ROLE}")


def tenant_session(workspace_id: str) -> Session:
    if not workspace_id:
        raise ValueError("tenant_session needs a workspace")
    return SessionLocal(info={"workspace_id": workspace_id})


def get_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
