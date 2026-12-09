"""Accounts, sessions, roles and workspace membership."""
import pytest

from app.config import settings
from tests.test_api import API_KEY_ONLY, client, invoice_text, make_pdf, signup, upload  # noqa: F401

PASSWORD = "correct horse battery"


def login(client, email, password=PASSWORD):
    return client.post("/auth/login", json={"email": email, "password": password}, headers=API_KEY_ONLY)


def bearer(r) -> dict:
    return {**API_KEY_ONLY, "Authorization": f"Bearer {r.json()['token']}"}


# ---------- sign up and sign in ----------

def test_signup_creates_a_personal_workspace_owned_by_the_user(client):
    r = client.post("/auth/signup", json={"email": "  Ada@Example.TEST ", "password": PASSWORD, "name": "Ada"},
                    headers=API_KEY_ONLY)
    assert r.status_code == 201
    body = r.json()
    assert body["user"]["email"] == "ada@example.test"  # normalized
    assert body["workspace"]["name"] == "Ada's workspace" and body["role"] == "owner"
    assert len(body["token"]) >= 40
    me = client.get("/auth/me", headers=bearer(r)).json()
    assert me["user"]["email"] == "ada@example.test" and me["role"] == "owner"


@pytest.mark.parametrize("email,password,why", [
    ("not-an-email", PASSWORD, "valid email"), ("a@b.co", "short", "at least 10")])
def test_signup_rejects_bad_input(client, email, password, why):
    r = client.post("/auth/signup", json={"email": email, "password": password}, headers=API_KEY_ONLY)
    assert r.status_code == 422 and why in r.text


def test_signup_twice_with_one_email_is_refused(client):
    signup(client, "same@example.test")
    r = client.post("/auth/signup", json={"email": "SAME@example.test", "password": PASSWORD},
                    headers=API_KEY_ONLY)
    assert r.status_code == 409


def test_login_and_logout(client):
    signup(client, "bob@example.test")
    assert login(client, "bob@example.test", "wrong password!").status_code == 401
    assert login(client, "nobody@example.test").status_code == 401
    assert login(client, "nobody@example.test").json()["detail"] == login(
        client, "bob@example.test", "wrong password!").json()["detail"]  # no hint which one was wrong
    r = login(client, "BOB@example.test")
    assert r.status_code == 200
    h = bearer(r)
    assert client.get("/documents", headers=h).status_code == 200
    assert client.post("/auth/logout", headers=h).status_code == 204
    assert client.get("/documents", headers=h).status_code == 401  # the token is dead


def test_password_is_stored_hashed(client, db_session):
    from app.models import User
    signup(client, "hash@example.test")
    user = db_session.query(User).filter_by(email="hash@example.test").one()
    assert user.password_hash.startswith("$argon2id$") and PASSWORD not in user.password_hash


def test_session_token_is_stored_hashed(client, db_session):
    from app.models import AuthSession
    signup(client, "tok@example.test")
    token = login(client, "tok@example.test").json()["token"]
    stored = [s.token_hash for s in db_session.query(AuthSession)]
    assert token not in stored and len(stored[0]) == 64


def test_expired_session_is_refused(client, db_session):
    from datetime import datetime, timedelta, timezone
    from app.auth import token_hash
    from app.models import AuthSession
    h = signup(client)
    sess = db_session.get(AuthSession, token_hash(h["Authorization"].split()[1]))
    sess.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    r = client.get("/documents", headers=h)
    assert r.status_code == 401 and "expired" in r.text


def test_data_endpoints_need_a_session_as_well_as_the_api_key(client):
    for path in ("/documents", "/invoices", "/stats", "/search?q=a", "/auth/me"):
        assert client.get(path, headers=API_KEY_ONLY).status_code == 401
        assert client.get(path, headers={**API_KEY_ONLY, "Authorization": "Bearer forged"}).status_code == 401


def login_from(client, ip, email, password=PASSWORD):
    return client.post("/auth/login", json={"email": email, "password": password},
                       headers={**API_KEY_ONLY, "X-Client-IP": ip})


def test_login_is_rate_limited(client, monkeypatch):
    monkeypatch.setattr(settings, "login_attempts_per_15min", 3)
    signup(client, "slow@example.test")
    codes = [login_from(client, "10.0.0.1", "slow@example.test", "wrong password!").status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]
    assert login_from(client, "10.0.0.1", "slow@example.test").status_code == 429  # even the right password, for now


def test_successful_sign_ins_are_not_counted(client, monkeypatch):
    monkeypatch.setattr(settings, "login_attempts_per_15min", 3)
    signup(client, "busy@example.test")
    assert [login_from(client, "10.0.0.2", "busy@example.test").status_code for _ in range(6)] == [200] * 6


def test_someone_failing_on_purpose_does_not_lock_the_owner_out(client, monkeypatch):
    monkeypatch.setattr(settings, "login_attempts_per_15min", 3)
    signup(client, "victim@example.test")
    for _ in range(4):
        login_from(client, "203.0.113.9", "victim@example.test", "guessing!!")
    assert login_from(client, "203.0.113.9", "victim@example.test").status_code == 429
    # the account's owner, signing in from their own address, is not affected
    assert login_from(client, "198.51.100.7", "victim@example.test").status_code == 200


def test_one_address_failing_across_many_accounts_is_limited(client, monkeypatch):
    monkeypatch.setattr(settings, "login_attempts_per_15min", 2)  # 10 failures per IP
    signup(client, "spray@example.test")
    for i in range(10):
        assert login_from(client, "10.9.9.9", f"nobody{i}@example.test", "password1!").status_code == 401
    assert login_from(client, "10.9.9.9", "spray@example.test").status_code == 429
    assert login_from(client, "10.9.9.8", "spray@example.test").status_code == 200


# ---------- workspaces and roles ----------

def _add(client, owner_h, email, role):
    return client.post("/workspace/members", json={"email": email, "role": role}, headers=owner_h)


def _switch_to_owners_workspace(client, h, owner_h):
    ws = client.get("/auth/me", headers=owner_h).json()["workspace"]["id"]
    assert client.post("/auth/workspace", json={"workspace_id": ws}, headers=h).status_code == 200


def test_member_edits_only_own_uploads_admin_edits_all_viewer_reads_only(client, tmp_path):
    owner = signup(client, "own@example.test")
    member, viewer = signup(client, "mem@example.test"), signup(client, "view@example.test")
    assert _add(client, owner, "mem@example.test", "member").status_code == 201
    assert _add(client, owner, "view@example.test", "viewer").status_code == 201
    _switch_to_owners_workspace(client, member, owner)
    _switch_to_owners_workspace(client, viewer, owner)

    (owners_doc,) = upload_as(client, owner, make_pdf(tmp_path / "o.pdf", invoice_text("O-1")))
    (members_doc,) = upload_as(client, member, make_pdf(tmp_path / "m.pdf", invoice_text("M-1")))
    o_inv = client.get(f"/documents/{owners_doc['id']}", headers=owner).json()["invoices"][0]
    m_inv = client.get(f"/documents/{members_doc['id']}", headers=owner).json()["invoices"][0]

    # everyone in the workspace sees both documents
    for h in (owner, member, viewer):
        assert client.get("/documents", headers=h).json()["total"] == 2
    # the member edits their own upload, not the owner's
    assert client.patch(f"/invoices/{m_inv['id']}", json={"tax": 10}, headers=member).status_code == 200
    r = client.patch(f"/invoices/{o_inv['id']}", json={"tax": 10}, headers=member)
    assert r.status_code == 403 and "uploaded" in r.text
    assert client.post(f"/documents/{owners_doc['id']}/reprocess", headers=member).status_code == 403
    assert client.get(f"/invoices/{o_inv['id']}", headers=member).json()["can_edit"] is False
    assert client.get(f"/invoices/{m_inv['id']}", headers=member).json()["can_edit"] is True
    # the owner edits anything
    assert client.patch(f"/invoices/{m_inv['id']}", json={"tax": 10}, headers=owner).status_code == 200
    # the viewer can't upload or edit
    r = client.post("/documents", files=[("files", ("v.pdf", b"%PDF"))], headers=viewer)
    assert r.status_code == 403
    assert client.patch(f"/invoices/{m_inv['id']}", json={"tax": 10}, headers=viewer).status_code == 403


def upload_as(client, headers, *paths):
    files = [("files", (p.name, p.read_bytes())) for p in paths]
    r = client.post("/documents", files=files, headers=headers)
    assert r.status_code == 202, r.text
    return r.json()["documents"]


def test_history_names_who_corrected(client, tmp_path):
    h = signup(client, "carol@example.test", "Carol")
    (doc,) = upload_as(client, h, make_pdf(tmp_path / "a.pdf", invoice_text("C-1")))
    inv = client.get(f"/documents/{doc['id']}", headers=h).json()["invoices"][0]
    client.patch(f"/invoices/{inv['id']}", json={"tax": 12, "note": "checked"}, headers=h)
    hist = client.get(f"/invoices/{inv['id']}", headers=h).json()["history"]
    assert hist[-1]["event"] == "correction" and hist[-1]["by"] == "Carol"
    events = client.get(f"/documents/{doc['id']}", headers=h).json()["events"]
    assert events[0]["event"] == "uploaded" and events[0]["by"] == "Carol"
    assert "by" not in events[1]  # the worker's own events name nobody


def test_membership_rules(client):
    owner = signup(client, "boss@example.test")
    admin = signup(client, "adm@example.test")
    signup(client, "x@example.test")
    assert _add(client, owner, "ghost@example.test", "member").status_code == 404
    assert _add(client, owner, "adm@example.test", "admin").status_code == 201
    assert _add(client, owner, "adm@example.test", "member").status_code == 409
    _switch_to_owners_workspace(client, admin, owner)
    # an admin can't create owners or touch the owner
    assert _add(client, admin, "x@example.test", "owner").status_code == 403
    me = client.get("/auth/me", headers=owner).json()["user"]["id"]
    assert client.patch(f"/workspace/members/{me}", json={"role": "member"}, headers=admin).status_code == 403
    assert client.delete(f"/workspace/members/{me}", headers=admin).status_code == 403
    # the last owner can't leave or be demoted
    assert client.delete(f"/workspace/members/{me}", headers=owner).status_code == 409
    assert client.patch(f"/workspace/members/{me}", json={"role": "admin"}, headers=owner).status_code == 409
    members = client.get("/workspace/members", headers=admin).json()["members"]
    assert {m["email"]: m["role"] for m in members} == {"boss@example.test": "owner", "adm@example.test": "admin"}


def test_removed_member_loses_access_at_once(client, tmp_path):
    owner, member = signup(client, "o2@example.test"), signup(client, "m2@example.test")
    _add(client, owner, "m2@example.test", "member")
    _switch_to_owners_workspace(client, member, owner)
    (doc,) = upload_as(client, owner, make_pdf(tmp_path / "a.pdf", invoice_text("R-1")))
    assert client.get(f"/documents/{doc['id']}", headers=member).status_code == 200
    uid = client.get("/auth/me", headers=member).json()["user"]["id"]
    assert client.delete(f"/workspace/members/{uid}", headers=owner).status_code == 204
    # the session falls back to the member's own workspace, where the document doesn't exist
    assert client.get(f"/documents/{doc['id']}", headers=member).status_code == 404
    assert client.get("/auth/me", headers=member).json()["role"] == "owner"


def test_switch_to_a_workspace_you_are_not_in_is_refused(client):
    a, b = signup(client), signup(client)
    ws_b = client.get("/auth/me", headers=b).json()["workspace"]["id"]
    assert client.post("/auth/workspace", json={"workspace_id": ws_b}, headers=a).status_code == 404


def test_retry_count_covers_only_what_the_caller_may_retry(client, tmp_path, db_session, monkeypatch):
    from app.api import documents as documents_api
    from app.models import Document
    monkeypatch.setattr(documents_api, "enqueue_document", lambda doc_id, job_id=None: None)
    owner = signup(client, "fo@example.test")
    member, viewer = signup(client, "fm@example.test"), signup(client, "fv@example.test")
    assert _add(client, owner, "fm@example.test", "member").status_code == 201
    assert _add(client, owner, "fv@example.test", "viewer").status_code == 201
    _switch_to_owners_workspace(client, member, owner)
    _switch_to_owners_workspace(client, viewer, owner)
    docs = [*upload_as(client, owner, make_pdf(tmp_path / "o.pdf", invoice_text("FO-1"))),
            *upload_as(client, member, make_pdf(tmp_path / "m.pdf", invoice_text("FM-1")))]
    for d in docs:
        db_session.get(Document, d["id"]).status = "failed"
    db_session.commit()

    counts = {who: client.get("/stats", headers=h).json()["failed_you_can_retry"]
              for who, h in (("owner", owner), ("member", member), ("viewer", viewer))}
    assert counts == {"owner": 2, "member": 1, "viewer": 0}
    # and it matches what reprocess-failed then re-runs for the member
    assert client.post("/documents/reprocess-failed", headers=member).json()["requeued"] == [docs[1]["id"]]


def test_owner_count_waits_for_a_concurrent_owner_change(client):
    """_owners() locks the owner rows: while one request is demoting an owner, another request's
    count waits for it and then sees the result, so two owners can't demote each other at once."""
    import threading
    from sqlalchemy import select
    from app.api.accounts import _owners
    from app.db import SessionLocal
    from app.models import Membership
    a = signup(client, "oa@example.test")
    signup(client, "ob@example.test")
    assert _add(client, a, "ob@example.test", "owner").status_code == 201
    ws = client.get("/auth/me", headers=a).json()["workspace"]["id"]

    first = SessionLocal()
    try:
        assert _owners(first, ws) == 2
        first.scalars(select(Membership).where(Membership.workspace_id == ws)).all()[-1].role = "admin"
        first.flush()  # demoted, not yet committed
        seen = []

        def count():
            with SessionLocal() as second:
                seen.append(_owners(second, ws))

        t = threading.Thread(target=count)
        t.start()
        t.join(1.0)
        assert t.is_alive() and seen == []  # waiting for the first transaction
        first.commit()
        t.join(10)
        assert seen == [1]  # and then counts the owners as they are now
    finally:
        first.close()
