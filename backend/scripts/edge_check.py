"""Edge cases against the running stack: legacy .xls, concurrent upload burst, race on duplicates.

  docker compose exec api sh -c "pip install -q --user xlwt && python scripts/edge_check.py"
"""
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import fitz
import httpx

from signin import sign_in

API = os.environ.get("E2E_API", "http://localhost:8000")
KEY = {"X-API-Key": os.environ.get("API_KEY", "change-me")}
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'✅' if ok else '❌'} {name}" + (f"  — {detail}" if detail else ""), flush=True)


def upload(c, path):
    r = c.post(f"{API}/documents", files=[("files", (path.name, path.read_bytes()))], headers=KEY)
    r.raise_for_status()
    return r.json()["documents"][0]


def wait(c, ids, timeout=600):
    end = time.time() + timeout
    while time.time() < end:
        docs = [c.get(f"{API}/documents/{i}", headers=KEY).json() for i in ids]
        if all(d["status"] in ("completed", "needs_review", "not_invoice", "failed") for d in docs):
            return docs
        time.sleep(2)
    raise TimeoutError


def pdf(path, num, supplier="Edge Corp", total=110.0):
    doc = fitz.open()
    doc.new_page().insert_text((50, 60), (
        f"{supplier}\nINVOICE #{num}\nDate: 2024-07-01\nBill To: Burst Ltd\n"
        f"Consulting  1 x 100.00 = 100.00\nSubtotal 100.00\nTax 10.00\nTOTAL USD {total:.2f}"), fontsize=11)
    doc.save(path)
    return path


def main():
    tmp = Path(tempfile.mkdtemp())
    c = httpx.Client(timeout=120)
    KEY.update(sign_in(c, API, KEY))

    # ---- legacy .xls (BIFF, read with xlrd) ----
    import xlwt
    wb = xlwt.Workbook()
    ws = wb.add_sheet("Ledger 2003")
    for col, h in enumerate(["Invoice No", "Vendor", "Date", "Net", "VAT", "Gross", "Currency"]):
        ws.write(0, col, h)
    for col, v in enumerate(["XLS-001", "Legacy Systems", "2024-02-01", 500, 75, 575, "EUR"]):
        ws.write(1, col, v)
    wb.save(str(tmp / "legacy.xls"))
    d = upload(c, tmp / "legacy.xls")
    check("Legacy .xls detected as xls", d.get("file_type") == "xls", str(d.get("file_type") or d))
    (d,) = wait(c, [d["id"]])
    inv = d["invoices"][0] if d["invoices"] else {}
    check(".xls parsed with unusual headers (Net/VAT/Gross mapped by Gemini)",
          inv.get("invoice_number") == "XLS-001" and inv.get("subtotal") == 500 and inv.get("tax") == 75
          and inv.get("total") == 575 and inv.get("currency") == "EUR",
          f"{ {k: inv.get(k) for k in ('invoice_number', 'subtotal', 'tax', 'total', 'currency')} }")

    # ---- concurrent burst: 15 distinct + 5 copies of the same invoice, all at once ----
    files = [pdf(tmp / f"burst_{i:02d}.pdf", f"BURST-{i:03d}") for i in range(15)]
    files += [pdf(tmp / f"race_{i}.pdf", "RACE-777") for i in range(5)]
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=20) as pool:
        uploaded = list(pool.map(lambda p: upload(c, p), files))
    up_s = time.time() - t0
    check("20 simultaneous uploads accepted", all("id" in u for u in uploaded), f"in {up_s:.1f}s")
    docs = wait(c, [u["id"] for u in uploaded])
    total_s = time.time() - t0
    ok = [x for x in docs if x["status"] != "failed"]
    check("All 20 processed, none failed", len(ok) == 20,
          f"{total_s:.0f}s total with 2 workers ({total_s / 20:.1f}s per document effective)")
    distinct = [x for x in docs if x["filename"].startswith("burst_")]
    check("Distinct invoices are not flagged as duplicates",
          all(x["status"] == "completed" for x in distinct),
          f"{sum(x['status'] == 'completed' for x in distinct)}/15 completed")
    race = [x for x in docs if x["filename"].startswith("race_")]
    dup_counts = [sum(1 for i in x["invoices"][0]["issues"] if i["code"] == "DUPLICATE_INVOICE")
                  for x in race if x["invoices"]]
    check("Race: each of 5 parallel copies flagged against the other 4",
          dup_counts == [4] * 5, f"duplicate flags per copy: {dup_counts}")
    attempts = [x["attempts"] for x in docs]
    check("No document was processed twice", attempts == [1] * 20, f"attempts: {set(attempts)}")

    print(f"\n{sum(results)}/{len(results)} edge checks passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
