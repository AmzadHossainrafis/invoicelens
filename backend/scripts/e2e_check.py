"""End-to-end check against the running stack (real OCR + real Gemini).

  docker compose exec api python scripts/e2e_check.py
"""
import io
import os
import sys
import tempfile
import time
from pathlib import Path

import fitz
import httpx

from signin import sign_in
import pandas as pd
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent))
from make_samples import INVOICES, font, invoice_lines, main as make_samples  # noqa: E402

API = os.environ.get("E2E_API", "http://localhost:8000")
KEY = {"X-API-Key": os.environ.get("API_KEY", "change-me")}
results: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(f"{'✅' if ok else '❌'} {name}" + (f"  — {detail}" if detail else ""), flush=True)


def upload(c, *paths):
    files = [("files", (Path(p).name, open(p, "rb"))) for p in paths]
    r = c.post(f"{API}/documents", files=files, headers=KEY)
    r.raise_for_status()
    return r.json()["documents"]


def wait(c, doc_id, timeout=600):
    end = time.time() + timeout
    while time.time() < end:
        d = c.get(f"{API}/documents/{doc_id}", headers=KEY).json()
        if d["status"] in ("completed", "needs_review", "not_invoice", "failed"):
            return d
        time.sleep(1.5)
    raise TimeoutError(doc_id)


def big_pdf(path: Path, n_invoices=30):
    """n invoices, each spanning 2 pages (items on page 1, totals on page 2)."""
    doc, truth = fitz.open(), []
    for k in range(n_invoices):
        items = [(f"Part {k}-{j}", j + 1, 10.0 + k) for j in range(3)]
        lines, sub, tax, total = invoice_lines(f"BIG-{k:04d}", f"2024-05-{k % 28 + 1:02d}",
                                               "Contoso Industrial", "Fabrikam Inc", items)
        cut = len(lines) - 4
        doc.new_page().insert_text((50, 60), "\n".join(lines[:cut] + ["(continued on next page)"]),
                                   fontname="cour", fontsize=10)
        doc.new_page().insert_text((50, 60), "\n".join([f"Invoice BIG-{k:04d} - page 2"] + lines[cut:]),
                                   fontname="cour", fontsize=10)
        truth.append({"invoice_number": f"BIG-{k:04d}", "total": round(total, 2)})
    doc.save(path)
    return truth


def main():
    tmp = Path(tempfile.mkdtemp())
    make_samples(tmp)
    c = httpx.Client(timeout=120)
    KEY.update(sign_in(c, API, KEY))

    # ---------- security & input handling ----------
    r = c.post(f"{API}/documents", files=[("files", ("a.pdf", b"%PDF"))])
    check("Upload without API key is rejected", r.status_code == 401, f"HTTP {r.status_code}")
    r = c.get(f"{API}/documents/does-not-exist", headers=KEY)
    check("Unknown document returns 404", r.status_code == 404)

    (tmp / "evil.exe").write_bytes(b"MZ\x90\x00")
    (tmp / "fake.pdf").write_bytes(b"this is not a pdf at all")
    (tmp / "empty.csv").write_bytes(b"")
    (tmp / "truncated.pdf").write_bytes((tmp / "acme_invoices.pdf").read_bytes()[:300])
    docs = upload(c, tmp / "evil.exe", tmp / "fake.pdf")
    check("Disallowed extension (.exe) rejected at upload", "error" in docs[0], docs[0].get("error"))
    check("Fake PDF (wrong content) rejected at upload", "error" in docs[1], docs[1].get("error"))

    big = Path(os.environ.get("BIG_PDF", tmp / "big_60_pages.pdf"))
    truth = big_pdf(big)

    # TIFF (2 pages) and CSV
    lines, *_ = invoice_lines(**INVOICES[0])
    frames = []
    for _ in range(2):
        img = Image.new("L", (1240, 700), 255)
        from PIL import ImageDraw
        ImageDraw.Draw(img).multiline_text((60, 60), "\n".join(lines), fill=0, font=font(22), spacing=10)
        frames.append(img)
    frames[0].save(tmp / "scan.tiff", save_all=True, append_images=frames[1:])
    pd.DataFrame([{"Invoice #": "CSV-1", "Date": "2024-06-01", "Supplier": "Northwind",
                   "Customer": "Contoso", "Subtotal": 100, "Tax": 5, "Total": 105, "Currency": "EUR"}]
                 ).to_csv(tmp / "invoices.csv", index=False)

    # password-protected PDF
    pw = fitz.open(tmp / "acme_invoices.pdf")
    pw.save(tmp / "locked.pdf", encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")

    files = ["acme_invoices.pdf", "bengal_scan.jpg", "ap_ledger.xlsx", "scan.tiff", "invoices.csv",
             "truncated.pdf", "empty.csv", "locked.pdf"]
    t0 = time.time()
    uploaded = {d["filename"]: d for d in upload(c, *(tmp / f for f in files))}
    big_doc = upload(c, big)[0]
    dup = upload(c, tmp / "acme_invoices.pdf")[0]
    check("Same file uploaded twice is detected", dup.get("duplicate_file_of") == uploaded["acme_invoices.pdf"]["id"])

    ids = {name: d["id"] for name, d in uploaded.items() if "id" in d}
    ids |= {"big": big_doc["id"], "dup": dup["id"]}
    for i in ids.values():
        wait(c, i)
    wall = time.time() - t0
    # re-read everything: later documents add cross-check flags to earlier ones
    done = {name: c.get(f"{API}/documents/{i}", headers=KEY).json() for name, i in ids.items()}
    check("Empty file rejected at upload", "error" in uploaded["empty.csv"], uploaded["empty.csv"].get("error"))

    def inv(name, num):
        return next((i for i in done[name]["invoices"] if i["invoice_number"] == num), None)

    def codes(i):
        return {x["code"] for x in i["issues"]} if i else set()

    # ---------- formats ----------
    a = done["acme_invoices.pdf"]
    check("Digital PDF: 2 invoices found, blank page skipped", len(a["invoices"]) == 2,
          f"{len(a['invoices'])} invoices, {a['page_count']} pages")
    i1 = inv("acme_invoices.pdf", "INV-2024-0101")
    check("Digital PDF: fields correct", i1 and i1["total"] == 220.0 and i1["invoice_date"] == "2024-03-15"
          and i1["currency"] == "USD" and len(i1["line_items"]) == 2, str(i1 and {k: i1[k] for k in ("total", "invoice_date")}))
    s = inv("bengal_scan.jpg", "BX-7781")
    check("Scanned JPG: OCR + extraction", s and s["subtotal"] == 1320.0 and s["total"] == 1500.0,
          f"method={done['bengal_scan.jpg']['pages'][0]['method']} ocr_conf={done['bengal_scan.jpg']['pages'][0]['ocr_confidence']}")
    check("Scanned JPG: wrong total caught", "TOTAL_MISMATCH" in codes(s))
    t = done["scan.tiff"]
    check("Multi-page TIFF: both pages OCR'd", t["page_count"] == 2 and t["status"] != "failed", t["status"])
    cs = inv("invoices.csv", "CSV-1")
    check("CSV parsed", cs and cs["total"] == 105.0 and cs["currency"] == "EUR")
    led = done["ap_ledger.xlsx"]
    check("XLSX: 2 sheets read, 3 ledger rows -> 3 invoices", led["page_count"] == 2 and len(led["invoices"]) == 3)

    # ---------- validation & cross-checks ----------
    check("PDF↔Excel: matching invoice verified", "CROSS_VERIFIED" in codes(inv("ap_ledger.xlsx", "INV-2024-0101")))
    check("PDF↔Excel: amount mismatch flagged", "CROSS_MISMATCH" in codes(inv("acme_invoices.pdf", "INV-2024-0102")))
    check("PDF↔PDF: duplicate invoice flagged", "DUPLICATE_INVOICE" in codes(inv("dup", "INV-2024-0101")))
    check("Scan↔Excel: mismatch flagged", "CROSS_MISMATCH" in codes(s))

    # ---------- failures: refused at upload by the integrity guardrail ----------
    for name, why in [("truncated.pdf", "Corrupted PDF"), ("locked.pdf", "password-protected")]:
        u = uploaded[name]
        check(f"{why} file refused at upload", "id" not in u and why in u.get("error", ""), u.get("error"))
        check(f"Refusal of {name} doesn't leak server paths", "/data/" not in u.get("error", ""))

    # ---------- reprocess ----------
    r = c.post(f"{API}/documents/{ids['invoices.csv']}/reprocess", headers=KEY)
    d = wait(c, ids["invoices.csv"])
    check("Reprocess a finished document", r.status_code == 202 and d["attempts"] == 2
          and d["status"] == done["invoices.csv"]["status"], f"attempts={d['attempts']}")
    r = c.post(f"{API}/documents/{a['id']}/reprocess", headers=KEY)
    a2 = wait(c, a["id"])
    check("Reprocess successful doc is idempotent (no duplicated invoices/issues)",
          len(a2["invoices"]) == 2 and sum(len(i["issues"]) for i in a2["invoices"]) ==
          sum(len(i["issues"]) for i in a["invoices"]),
          f"{len(a2['invoices'])} invoices")

    # ---------- large document ----------
    b = done["big"]
    found = {i["invoice_number"]: i for i in b["invoices"]}
    correct = sum(1 for tr in truth if found.get(tr["invoice_number"], {}).get("total") == tr["total"])
    check(f"60-page PDF: {len(truth)} two-page invoices found", len(found) == len(truth),
          f"found {len(found)}, totals correct {correct}/{len(truth)}, {b['processing_ms'] / 1000:.1f}s "
          f"({b['processing_ms'] / b['page_count']:.0f} ms/page)")
    check("60-page PDF: every invoice spans 2 pages (chunk merge works)",
          all(i["page_end"] - i["page_start"] == 1 for i in b["invoices"]))

    # ---------- Day 3: search ----------
    def search(q, mode):
        r = c.get(f"{API}/search", params={"q": q, "mode": mode, "limit": 5}, headers=KEY)
        body = r.json()
        # e.g. 503 when the embedding quota is exhausted: record a failed check, keep going
        return body if r.status_code == 200 else {"results": [], "warning": body.get("detail")}

    r = search("BX-7781", "keyword")
    check("Keyword search by invoice number", r["results"] and r["results"][0]["invoice"]["invoice_number"] == "BX-7781"
          if r["results"] and r["results"][0]["type"] == "invoice" else False)
    r = search("welding", "keyword")
    check("Keyword full-text search in page text", any(h["filename"] == "acme_invoices.pdf" for h in r["results"]),
          r["results"][0]["snippet"][:60] if r["results"] else "no hits")
    for q, expect in [("fasteners and hardware", "Acme Supplies Ltd"), ("stationery and office supplies", "Bengal Paper Mills")]:
        r = search(q, "semantic")
        top = next((h for h in r["results"] if h["type"] == "invoice"), None)
        got = top and top["invoice"]["supplier_name"]
        check(f"Semantic search '{q}' (words not in document)", got and got.lower() == expect.lower(),
              f"top={got} score={top and top['score']}" if r["results"] else f"error: {r['warning']}")
    r = search("paper", "hybrid")
    check("Hybrid search (keyword + semantic)", r["results"] and r["warning"] is None,
          f"{len(r['results'])} results" + (f"; {r['warning']}" if r["warning"] else ""))

    # ---------- Day 3: corrections ----------
    s = inv("bengal_scan.jpg", "BX-7781")
    r = c.patch(f"{API}/invoices/{s['id']}", json={"total": 1452.0, "note": "verified with supplier"}, headers=KEY).json()
    codes_after = {x["code"] for x in r["issues"]}
    check("Correction clears TOTAL_MISMATCH and CROSS_MISMATCH", not {"TOTAL_MISMATCH", "CROSS_MISMATCH"} & codes_after,
          f"issues now: {sorted(codes_after)}")
    ledger_bx = next(i for i in c.get(f"{API}/documents/{led['id']}", headers=KEY).json()["invoices"]
                     if i["invoice_number"] == "BX-7781")
    check("Correction re-verifies the ledger row too", {x["code"] for x in ledger_bx["issues"]} == {"CROSS_VERIFIED"})
    h = c.get(f"{API}/invoices/{s['id']}", headers=KEY).json()["history"]
    check("Correction recorded in history", h and h[0]["detail"]["changes"]["total"] == [1500.0, 1452.0])
    st = c.get(f"{API}/stats", headers=KEY).json()
    # the workspace holds what this run uploaded (more if E2E_EMAIL names an account used before)
    check("Stats endpoint counts this workspace's documents", st["documents"] >= len(ids) and st["invoices"] >= 1,
          f"{st['documents']} documents, {st['invoices']} invoices, {st['invoices_needing_review']} need review")

    # ---------- summary ----------
    ok = sum(1 for _, p, _ in results if p)
    print(f"\n{ok}/{len(results)} checks passed · wall time {wall:.1f}s")
    print("Processing time per document:")
    for name, d in done.items():
        if d.get("processing_ms"):
            print(f"  {d['filename']:<22} {d['processing_ms']:>7} ms  {d['page_count']:>3} pages  {d['status']}")
    sys.exit(0 if ok == len(results) else 1)


if __name__ == "__main__":
    main()
