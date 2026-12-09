"""Live check of every API endpoint on the running stack. Needs no Gemini key.

  docker compose exec api python scripts/api_smoke.py

Run in CI on every push (.github/workflows/ci-cd.yml). Upload, auth, guardrails, downloads,
page images, invoice correction and approval, search, reprocess, stats, metrics and the web
app's proxy are all checked against the real services (Postgres, Redis, workers, web).

It signs up two throwaway accounts (smoke-<random>@example.test): one does everything, the
other checks that it can't see any of it.

Without a Gemini key, uploaded documents end as "failed" (extraction needs Gemini), so the
invoice endpoints are tested on one invoice this script inserts into the database itself.
Results that depend on Gemini are reported (INFO), never asserted. Exit code 1 on any failure.
It leaves its test documents in the database.

Env: E2E_API (default http://localhost:8000), E2E_WEB (default http://web:3000/api; empty to
skip the proxy checks), API_KEY.
"""
import os
import sys
import time
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # the backend: app.*

API = os.environ.get("E2E_API", "http://localhost:8000")
WEB = os.environ.get("E2E_WEB", "http://web:3000/api")
KEY = {"X-API-Key": os.environ.get("API_KEY", "change-me")}
K = dict(KEY)  # + the signed-in user's session, once main() has signed up
PASSWORD = "smoke-test-password"
D = Path(__file__).resolve().parent.parent / "eval" / "dataset"
NO_ID = "00000000-0000-0000-0000-000000000000"
TERMINAL = {"completed", "needs_review", "failed"}
results: list[bool] = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""), flush=True)


def info(name, detail):
    print(f"INFO  {name}  [{detail}]", flush=True)


def items(r) -> list:
    body = r.json()
    return body.get("documents") or body.get("invoices") or body.get("items") or []


def signup(c: httpx.Client) -> tuple[str, dict]:
    email = f"smoke-{uuid.uuid4().hex[:10]}@example.test"
    r = c.post(f"{API}/auth/signup", headers=KEY, json={"email": email, "password": PASSWORD})
    check("POST /auth/signup -> 201 with a personal workspace",
          r.status_code == 201 and r.json().get("role") == "owner", str(r.status_code))
    return email, {**KEY, "Authorization": f"Bearer {r.json()['token']}"}


def seed_invoice(workspace_id: str) -> str:
    """One invoice whose total is wrong (100 + 15 != 120), validated by the app's own rules."""
    from app.db import SessionLocal
    from app.models import Document, Invoice, LineItem
    from app.validation.service import revalidate
    tag = uuid.uuid4().hex[:8]
    with SessionLocal() as s:
        doc = Document(filename=f"api-smoke-{tag}.csv", stored_path="/nonexistent", file_type="csv",
                       size_bytes=0, sha256=tag.ljust(64, "0"), status="needs_review",
                       workspace_id=workspace_id)
        s.add(doc)
        s.flush()
        inv = Invoice(document_id=doc.id, workspace_id=workspace_id, invoice_number=f"SMOKE-{tag}", source="spreadsheet",
                      invoice_date="2026-01-15", supplier_name=f"Smoketest Supplies {tag}",
                      customer_name="CI Customer", subtotal=100, tax=15, total=120, currency="USD",
                      confidence={}, needs_review=False)
        inv.line_items = [LineItem(position=0, description="Ergonomic office chair", quantity=1,
                                   unit_price=100, amount=100)]
        s.add(inv)
        s.flush()
        revalidate(s, inv)
        s.commit()
        return inv.id


def main() -> int:
    c = httpx.Client(timeout=60)

    # ---- health, metrics, auth ----
    for _ in range(60):  # the API may still be starting
        try:
            if c.get(f"{API}/health").status_code == 200:
                break
        except httpx.TransportError:
            pass
        time.sleep(2)
    r = c.get(f"{API}/health")
    check("GET /health without key -> 200", r.status_code == 200 and r.json() == {"status": "ok"}, r.text)
    r = c.get(f"{API}/metrics")
    check("GET /metrics without key -> 200", r.status_code == 200 and "invoicelens_dependency_up" in r.text)
    check("GET /documents without key -> 401", c.get(f"{API}/documents").status_code == 401)
    check("GET /documents with a wrong key -> 401",
          c.get(f"{API}/documents", headers={"X-API-Key": "wrong"}).status_code == 401)
    check("GET /documents with the key but no session -> 401",
          c.get(f"{API}/documents", headers=KEY).status_code == 401)

    # ---- accounts ----
    email, session = signup(c)
    K.update(session)
    _, other = signup(c)
    r = c.post(f"{API}/auth/login", headers=KEY, json={"email": email, "password": "wrong password"})
    check("POST /auth/login with a wrong password -> 401", r.status_code == 401)
    r = c.post(f"{API}/auth/login", headers=KEY, json={"email": email.upper(), "password": PASSWORD})
    check("POST /auth/login -> 200 with a token", r.status_code == 200 and len(r.json().get("token", "")) > 30)
    me = c.get(f"{API}/auth/me", headers=K).json()
    check("GET /auth/me -> the user, workspace and role", me.get("user", {}).get("email") == email
          and me.get("role") == "owner", str(me)[:80])
    workspace_id = me["workspace"]["id"]
    check("GET /documents signed in -> 200, a new workspace is empty",
          c.get(f"{API}/documents", headers=K).json().get("total") == 0)
    check("GET /workspace/members -> 1 owner",
          [m["role"] for m in c.get(f"{API}/workspace/members", headers=K).json()["members"]] == ["owner"])

    # ---- upload guardrails ----
    bad = {"corrupt_not_an_image.jpg": (D / "corrupt_not_an_image.jpg").read_bytes(),
           "corrupt_zip.xlsx": (D / "corrupt_zip.xlsx").read_bytes(),
           "letter.docx": b"PK\x03\x04" + b"\0" * 100,
           "page.pdf": b"<!DOCTYPE html><html><body>invoice</body></html>",
           "empty.csv": b"",
           "setup.exe": b"MZ\x90\0" + b"\0" * 100}
    r = c.post(f"{API}/documents", headers=K, files=[("files", (n, b)) for n, b in bad.items()])
    check(f"POST /documents with {len(bad)} bad files -> 202", r.status_code == 202, str(r.status_code))
    for e in r.json().get("documents", []):
        check(f"  refused {e['filename']}", e.get("error") and not e.get("id"), (e.get("error") or "ACCEPTED")[:90])

    r = c.post(f"{API}/documents", headers=K, files=[("files", ("corrupt_truncated.pdf",
                                                                (D / "corrupt_truncated.pdf").read_bytes()))])
    e = r.json()["documents"][0]
    check("  repairable PDF accepted with a warning", e.get("id") and any("repaired" in w for w in e.get("warnings", [])),
          "; ".join(e.get("warnings", [])) or e.get("error", ""))

    good = ["digital_00.pdf", "image_00.png", "eu_lines.csv", "ap_ledger_q1.xlsx", "fax_batch.tiff"]
    r = c.post(f"{API}/documents", headers=K, files=[("files", (n, (D / n).read_bytes())) for n in good])
    docs = r.json().get("documents", [])
    check(f"POST /documents with {len(good)} valid files -> 202, all queued",
          r.status_code == 202 and len(docs) == len(good) and all(d.get("id") and d["status"] == "queued" for d in docs),
          ", ".join(f"{d['filename']}:{d.get('status') or d.get('error')}" for d in docs))
    ids = {d["filename"]: d["id"] for d in docs if d.get("id")}
    check("POST /documents with no files -> 422", c.post(f"{API}/documents", headers=K).status_code == 422)
    if len(ids) != len(good):
        print("Uploads failed; stopping.")
        return 1

    # ---- the workers pick the documents up ----
    st: dict = {}
    end = time.time() + 300  # without Gemini a document fails after RQ's 2 retries (10 s, 60 s)
    while time.time() < end:
        st = {n: c.get(f"{API}/documents/{i}", headers=K).json() for n, i in ids.items()}
        if all(d["status"] in TERMINAL for d in st.values()):
            break
        time.sleep(3)
    check("workers took every document to a final status", all(d["status"] in TERMINAL for d in st.values()),
          ", ".join(f"{n}:{d['status']}" for n, d in st.items()))
    for n, d in st.items():
        info(f"processed {n}", f"{d['status']}; pages={d.get('page_count')}; "
                               f"invoices={len(d.get('invoices') or [])}; error={d.get('error')}")
    check("pages were read before the Gemini step", all((d.get("page_count") or 0) >= 1 for d in st.values()))

    # ---- document endpoints ----
    r = c.get(f"{API}/documents", headers=K, params={"limit": 3})
    check("GET /documents?limit=3", r.status_code == 200 and 0 < len(items(r)) <= 3, f"total {r.json().get('total')}")
    r = c.get(f"{API}/documents", headers=K, params={"status": "failed"})
    check("GET /documents?status=failed returns only failed ones",
          r.status_code == 200 and all(x["status"] == "failed" for x in items(r)))
    pdf_id = ids["digital_00.pdf"]
    d = c.get(f"{API}/documents/{pdf_id}", headers=K).json()
    check("GET /documents/{id} has pages and events", d.get("pages") and d.get("events"),
          f"{len(d.get('pages') or [])} pages, {len(d.get('events') or [])} events")
    r = c.get(f"{API}/documents/{pdf_id}/file", headers=K)
    check("GET /documents/{id}/file returns the original bytes",
          r.status_code == 200 and r.content == (D / "digital_00.pdf").read_bytes(), r.headers.get("content-type", ""))
    r = c.get(f"{API}/documents/{pdf_id}/pages/1/image", headers=K)
    check("GET /documents/{id}/pages/1/image -> PNG", r.status_code == 200 and r.content[:4] == b"\x89PNG", str(r.status_code))
    check("GET /documents/{id}/pages/999/image -> 404",
          c.get(f"{API}/documents/{pdf_id}/pages/999/image", headers=K).status_code == 404)
    check("GET /documents/{unknown} -> 404", c.get(f"{API}/documents/{NO_ID}", headers=K).status_code == 404)
    r = c.get(f"{API}/documents/not-a-uuid", headers=K)
    check("GET /documents/not-a-uuid -> 4xx", 400 <= r.status_code < 500, str(r.status_code))

    # ---- invoice endpoints, on an invoice inserted here ----
    inv_id = seed_invoice(workspace_id)
    inv = c.get(f"{API}/invoices/{inv_id}", headers=K).json()
    codes = {i["code"] for i in inv.get("issues", [])}
    check("GET /invoices/{id}", inv.get("id") == inv_id and inv.get("total") == 120, f"issues {sorted(codes)}")
    check("  validation flagged the wrong total", "TOTAL_MISMATCH" in codes and inv.get("needs_review") is True)
    r = c.get(f"{API}/invoices", headers=K, params={"needs_review": "true"})
    check("GET /invoices?needs_review=true includes it", r.status_code == 200 and any(i["id"] == inv_id for i in items(r)))
    r = c.get(f"{API}/invoices", headers=K, params={"q": inv["supplier_name"]})
    check("GET /invoices?q=<supplier> finds it", r.status_code == 200 and any(i["id"] == inv_id for i in items(r)))
    check("GET /invoices/{unknown} -> 404", c.get(f"{API}/invoices/{NO_ID}", headers=K).status_code == 404)
    r = c.patch(f"{API}/invoices/{inv_id}", headers={**K, "Content-Type": "application/json"}, content='{"total": NaN}')
    check("PATCH total=NaN -> 422", r.status_code == 422, str(r.status_code))
    r = c.patch(f"{API}/invoices/{inv_id}", headers=K, json={"total": 1e15})
    check("PATCH total=1e15 -> 422", r.status_code == 422, str(r.status_code))
    r = c.patch(f"{API}/invoices/{inv_id}", headers=K, json={"invoice_date": "15/01/2026"})
    check("PATCH a malformed date -> 422", r.status_code == 422, str(r.status_code))
    r = c.patch(f"{API}/invoices/{inv_id}", headers=K, json={"total": 115, "note": "api smoke test"})
    body = r.json()
    check("PATCH total=115 fixes the mismatch", r.status_code == 200 and body.get("changes", {}).get("total") == [120.0, 115.0]
          and "TOTAL_MISMATCH" not in {i["code"] for i in body.get("issues", [])}, str(body.get("changes")))
    r = c.patch(f"{API}/invoices/{inv_id}", headers=K, json={"total": 130})
    check("PATCH total=130 flags it again", r.status_code == 200 and r.json().get("needs_review") is True)
    r = c.patch(f"{API}/invoices/{inv_id}", headers=K, json={"approved": True})
    check("PATCH approved=true signs it off", r.status_code == 200 and r.json().get("needs_review") is False
          and r.json().get("approved") is True)

    # ---- search ----
    r = c.get(f"{API}/search", headers=K, params={"q": "office chair", "mode": "keyword"})  # a line item
    hits = r.json().get("results", []) if r.status_code == 200 else []
    check("GET /search mode=keyword finds the invoice by a line item", any((h.get("invoice") or {}).get("id") == inv_id for h in hits),
          f"{r.status_code}, {len(hits)} results")
    r = c.get(f"{API}/search", headers=K, params={"q": "office furniture", "mode": "semantic"})
    info("GET /search mode=semantic", f"{r.status_code} (503 without a Gemini key)")
    r = c.get(f"{API}/search", headers=K, params={"q": "office chair"})
    check("GET /search default mode -> 200 (falls back to keyword without Gemini)", r.status_code == 200,
          str(r.json().get("warning")))
    check("GET /search without q -> 422", c.get(f"{API}/search", headers=K).status_code == 422)

    # ---- reprocess ----
    r = c.post(f"{API}/documents/{pdf_id}/reprocess", headers=K)
    check("POST /documents/{id}/reprocess -> 202", r.status_code == 202, str(r.status_code))
    check("POST /documents/{unknown}/reprocess -> 404",
          c.post(f"{API}/documents/{NO_ID}/reprocess", headers=K).status_code == 404)
    r = c.post(f"{API}/documents/reprocess-failed", headers=K)
    check("POST /documents/reprocess-failed -> 2xx", 200 <= r.status_code < 300, str(r.status_code))

    # ---- stats ----
    r = c.get(f"{API}/stats", headers=K)
    check("GET /stats", r.status_code == 200 and r.json().get("invoices", 0) >= 1, str(r.json())[:100])

    # ---- isolation: the second account sees none of it ----
    check("another account: GET /documents -> empty", c.get(f"{API}/documents", headers=other).json()["total"] == 0)
    check("another account: GET /documents/{id} -> 404",
          c.get(f"{API}/documents/{pdf_id}", headers=other).status_code == 404)
    check("another account: GET /documents/{id}/file -> 404",
          c.get(f"{API}/documents/{pdf_id}/file", headers=other).status_code == 404)
    check("another account: GET /invoices/{id} -> 404", c.get(f"{API}/invoices/{inv_id}", headers=other).status_code == 404)
    check("another account: PATCH /invoices/{id} -> 404",
          c.patch(f"{API}/invoices/{inv_id}", headers=other, json={"total": 1}).status_code == 404)
    r = c.get(f"{API}/search", headers=other, params={"q": "office chair", "mode": "keyword"})
    check("another account: search finds nothing", r.status_code == 200 and r.json()["results"] == [])
    check("another account: GET /stats -> zeros", c.get(f"{API}/stats", headers=other).json()["documents"] == 0)

    # ---- web app proxy ----
    if WEB:
        r = c.get(f"{WEB}/stats")
        check("web proxy without a session: GET /api/stats -> 401", r.status_code == 401, str(r.status_code))
        w = httpx.Client(timeout=60)
        r = w.post(f"{WEB}/auth/login", json={"email": email, "password": PASSWORD})
        cookie = r.headers.get("set-cookie", "")
        check("web proxy sign-in sets an HttpOnly cookie and keeps the token out of the page",
              r.status_code == 200 and "HttpOnly" in cookie and "token" not in r.json(), cookie[:60])
        r = w.get(f"{WEB}/stats")
        check("web proxy adds the key and the session: GET /api/stats -> 200",
              r.status_code == 200 and r.json().get("invoices", 0) >= 1, str(r.status_code))
        r = w.post(f"{WEB}/auth/logout")
        check("web proxy sign-out -> 204, then 401", r.status_code == 204 and w.get(f"{WEB}/stats").status_code == 401)
        r = c.post(f"{WEB}/documents/reprocess-failed", headers={"Origin": "https://evil.example"})
        check("web proxy refuses a cross-site POST -> 403", r.status_code == 403, str(r.status_code))
        r = c.get(f"{WEB}/metrics")
        check("web proxy does not expose /metrics", r.status_code != 200 or "invoicelens_" not in r.text, str(r.status_code))

    # ---- metrics counted this traffic ----
    m = c.get(f"{API}/metrics").text
    check("/metrics counts hits by endpoint pattern",
          'route="/documents/{doc_id}"' in m and 'route="/invoices/{invoice_id}"' in m)
    check("/metrics never contains a document or invoice id", not any(i in m for i in [*ids.values(), inv_id]))
    check("/metrics counts refused uploads", "invoicelens_uploads_refused_total{" in m)
    check("/metrics reports Postgres and Redis up",
          'invoicelens_dependency_up{dependency="postgres"} 1.0' in m and 'invoicelens_dependency_up{dependency="redis"} 1.0' in m)

    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
