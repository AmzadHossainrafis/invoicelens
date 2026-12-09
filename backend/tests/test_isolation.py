"""Tenant isolation: another workspace's data is invisible and untouchable, through every
endpoint, through search, through duplicate and cross-document checks, and at the database
level (row-level security) even for a query that forgets the workspace filter."""
import pytest
from sqlalchemy import func, select, text

from tests.test_api import client, invoice_text, make_pdf, signup  # noqa: F401
from tests.test_accounts import upload_as


@pytest.fixture
def two_users(client, tmp_path):
    alice, bob = signup(client, "alice@example.test"), signup(client, "bob@example.test")
    (doc,) = upload_as(client, alice, make_pdf(tmp_path / "alice.pdf",
                                               invoice_text("A-100", item="Copper wire")))
    inv = client.get(f"/documents/{doc['id']}", headers=alice).json()["invoices"][0]
    return alice, bob, doc, inv


def test_other_users_documents_are_not_found_through_any_endpoint(client, two_users):
    alice, bob, doc, inv = two_users
    d, i = doc["id"], inv["id"]
    for method, path, body in [
        ("get", f"/documents/{d}", None), ("get", f"/documents/{d}/file", None),
        ("get", f"/documents/{d}/pages/1/image", None), ("post", f"/documents/{d}/reprocess", None),
        ("get", f"/invoices/{i}", None), ("patch", f"/invoices/{i}", {"total": 1.0}),
    ]:
        kw = {"json": body} if body else {}
        r = getattr(client, method)(path, headers=bob, **kw)
        assert r.status_code == 404, (method, path, r.status_code)  # not 403: existence stays hidden
    # and nothing changed
    assert client.get(f"/invoices/{i}", headers=alice).json()["total"] == 110.0


def test_lists_stats_and_bulk_actions_only_cover_your_workspace(client, two_users):
    alice, bob, doc, inv = two_users
    assert client.get("/documents", headers=bob).json() == {"total": 0, "documents": []}
    assert client.get("/invoices", headers=bob).json()["total"] == 0
    assert client.get(f"/invoices?document_id={doc['id']}", headers=bob).json()["total"] == 0
    s = client.get("/stats", headers=bob).json()
    assert s["documents"] == 0 and s["invoices"] == 0 and s["issues_by_code"] == {}
    assert client.get("/stats", headers=alice).json()["documents"] == 1
    assert client.post("/documents/reprocess-failed", headers=bob).json() == {"requeued": []}


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
def test_search_never_returns_another_workspace(client, two_users, mode):
    alice, bob, doc, inv = two_users
    for q in ("A-100", "Copper wire", "ACME"):
        assert client.get("/search", params={"q": q, "mode": mode}, headers=bob).json()["results"] == []
    assert client.get("/search", params={"q": "Copper wire", "mode": mode}, headers=alice).json()["results"]


def test_same_invoice_in_two_workspaces_is_not_a_duplicate(client, two_users, tmp_path):
    """The old leak: a duplicate check across all documents named the other tenant's file."""
    alice, bob, doc, inv = two_users
    (bobs,) = upload_as(client, bob, make_pdf(tmp_path / "bob.pdf", invoice_text("A-100", item="Copper wire")))
    bobs_inv = client.get(f"/documents/{bobs['id']}", headers=bob).json()["invoices"][0]
    assert bobs_inv["issues"] == [] and bobs_inv["needs_review"] is False
    assert all("bob.pdf" not in v["message"] for v in client.get(
        f"/invoices/{inv['id']}", headers=alice).json()["issues"])
    # within one workspace it is still caught
    (again,) = upload_as(client, bob, make_pdf(tmp_path / "bob2.pdf", invoice_text("A-100", item="Copper wire")))
    codes = [v["code"] for v in client.get(f"/documents/{again['id']}", headers=bob).json()["invoices"][0]["issues"]]
    assert "DUPLICATE_INVOICE" in codes


def test_same_file_uploaded_by_another_workspace_is_not_reported(client, two_users, tmp_path):
    alice, bob, doc, inv = two_users
    (same,) = upload_as(client, bob, tmp_path / "alice.pdf")
    assert same["duplicate_file_of"] is None


def test_files_are_stored_per_workspace(client, two_users, db_session):
    from pathlib import Path
    from app.models import Document
    alice, bob, doc, inv = two_users
    d = db_session.get(Document, doc["id"])
    assert Path(d.stored_path).parent.name == d.workspace_id


def test_row_level_security_hides_other_workspaces_even_without_a_filter(client, two_users, db_session):
    """Defense in depth: a tenant session that forgets `where workspace_id = ...` still sees
    only its own workspace's rows, and can't write into another workspace."""
    from app.db import tenant_session
    from app.models import Document, Invoice, LineItem, ProcessingEvent, ValidationIssue
    alice, bob, doc, inv = two_users
    bob_ws = client.get("/auth/me", headers=bob).json()["workspace"]["id"]
    alice_ws = client.get("/auth/me", headers=alice).json()["workspace"]["id"]

    with tenant_session(bob_ws) as s:
        for model in (Document, Invoice, LineItem, ValidationIssue, ProcessingEvent):
            assert s.scalar(select(func.count()).select_from(model)) == 0, model.__name__
        assert s.get(Document, doc["id"]) is None
        # direct SQL too, without the ORM
        assert s.execute(text("SELECT count(*) FROM document_pages")).scalar() == 0
        # and the tenant role can't read accounts at all
        with pytest.raises(Exception, match="permission denied"):
            s.execute(text("SELECT count(*) FROM users"))
    with tenant_session(bob_ws) as s:
        s.add(Document(filename="x.pdf", stored_path="/x", file_type="pdf", size_bytes=1, sha256="0" * 64,
                       workspace_id=alice_ws))
        with pytest.raises(Exception, match="row-level security"):
            s.flush()
    with tenant_session(alice_ws) as s:
        assert s.scalar(select(func.count()).select_from(Document)) == 1
    # the system session (workers) still sees everything
    assert db_session.scalar(select(func.count()).select_from(Document)) == 1


def test_orphans_from_before_accounts_are_claimed_by_one_workspace(client, two_users, db_session):
    from app.admin import claim_orphans
    from app.models import Document, Invoice
    alice, bob, doc, inv = two_users
    db_session.execute(text("UPDATE documents SET workspace_id = NULL"))
    db_session.execute(text("UPDATE invoices SET workspace_id = NULL"))
    db_session.execute(text("UPDATE document_pages SET workspace_id = NULL"))
    db_session.commit()
    assert client.get("/documents", headers=alice).json()["total"] == 0  # nobody sees orphans
    assert claim_orphans("BOB@example.test") == 1
    assert client.get("/documents", headers=bob).json()["total"] == 1
    assert client.get(f"/invoices/{inv['id']}", headers=bob).status_code == 200
    assert client.get("/documents", headers=alice).json()["total"] == 0
    db_session.expire_all()
    assert db_session.scalar(select(func.count()).select_from(Invoice).where(Invoice.workspace_id.is_(None))) == 0
    assert db_session.get(Document, doc["id"]).uploaded_by is not None
