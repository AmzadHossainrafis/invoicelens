"""Generate the labeled evaluation dataset (deterministic: same seed -> same files).

  python eval/generate_dataset.py [OUT_DIR] [SEED]   # default eval/dataset, seed 20241205
  python eval/generate_dataset.py eval/heldout 777   # held-out set: same recipe, unseen documents

Every document is rendered from structured ground truth, so labels are exact. The set is
built to be hard: 3 layouts, 3 font families, varied labels, US/EU number formats, 5 date
formats, 4 currencies, distractor numbers (PO no., due date, IBAN), missing fields, planted
arithmetic errors, duplicates, ledger mismatches, multi-invoice and multi-page PDFs,
scans, degraded phone photos, multi-page TIFF, XLSX/XLS/CSV ledgers with varied headers,
corrupted files and non-invoice documents.

labels.json: {"documents": [{"file", "category", "expect": "invoices"|"no_invoices"|"reject",
              "invoices": [{...fields, "line_items", "page", "expected_issues", "expect_review"}]}]}
"""
import io
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import cv2
import fitz
import numpy as np
import pandas as pd
from PIL import Image, ImageFilter

SEED = int(sys.argv[2]) if len(sys.argv) > 2 else 20241205
R = random.Random(SEED)
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent / "dataset")

SUPPLIERS = [
    ("Northwind Traders Ltd", "14 Mill Lane, Leeds LS1 4AB", ["Office chairs", "Desk lamps", "Filing cabinets", "Monitor arms"]),
    ("Brightline Electrical Supplies", "220 Industrial Ave, Austin TX 78701", ["Copper cable 2.5mm (100m)", "Circuit breaker 32A", "LED panel 60x60", "Junction box IP65"]),
    ("Meghna Paper & Stationery", "House 12, Road 5, Dhanmondi, Dhaka 1205", ["A4 paper ream 80gsm", "Ballpoint pens (box of 50)", "Stapler heavy duty", "Archive boxes"]),
    ("Alpenblick Software GmbH", "Leopoldstrasse 88, 80802 Munchen", ["Annual licence - Pro plan", "Implementation services (hours)", "Premium support", "Training workshop"]),
    ("Harbourview Catering Co.", "3 Quay Street, Cork T12 X2Y", ["Lunch buffet (per person)", "Coffee service", "Pastry platter", "Event staff (hours)"]),
    ("Summit Logistics Inc.", "900 Freight Rd, Memphis TN 38118", ["Pallet freight Memphis-Dallas", "Fuel surcharge", "Liftgate delivery", "Storage (pallet-week)"]),
    ("Greenleaf Cleaning Services", "77 Elm Street, Bristol BS1 5TR", ["Office cleaning (monthly)", "Window cleaning", "Carpet shampoo", "Waste removal"]),
    ("Rivera Print Studio", "Calle Mayor 21, 28013 Madrid", ["Business cards (500)", "Brochure tri-fold (1000)", "Roll-up banner", "Design hours"]),
    ("Chittagong Steel Fabricators", "Plot 9, BSCIC Estate, Chattogram", ["MS angle bar 50x50", "Steel plate 6mm", "Welding service (hours)", "Anti-rust coating"]),
    ("Pacific Coast IT Solutions", "1500 Market St, San Francisco CA 94102", ["Laptop 14in i7", "USB-C dock", "Network switch 24-port", "Setup & configuration"]),
]
CUSTOMERS = ["Globex Corporation", "Initech Ltd", "Umbrella Health Partners", "Stark Industrial Group",
             "Wayne Enterprises", "Acme Holdings plc", "Tyrell Manufacturing", "Soylent Foods Ltd",
             "Cyberdyne Systems", "Bluth Property Co."]
CURRENCIES = {"USD": ("$", "prefix", "us"), "EUR": ("EUR", "suffix", "eu"), "GBP": ("GBP", "prefix", "us"),
              "BDT": ("BDT", "suffix", "us")}
DATE_FORMATS = ["%Y-%m-%d", "%d/%m/%Y", "%B %d, %Y", "%d %b %Y", "%d.%m.%Y"]
NUMBER_LABELS = ["Invoice #", "Invoice No.", "Invoice Number:", "Bill No.", "Tax Invoice No."]
TAX_LABELS = ["VAT", "Sales Tax", "GST", "Tax"]
TOTAL_LABELS = ["TOTAL", "Amount Due", "Grand Total", "Balance Due", "Total Payable"]
FONTS = [("helv", "hebo"), ("tiro", "tibo"), ("cour", "cobo")]

documents: list[dict] = []


# ---------------------------------------------------------------- ground truth

def make_invoice(n_items=None, currency=None, missing=(), error=None, tax_rate=None, number=None):
    sup = R.choice(SUPPLIERS)
    currency = currency or R.choice(list(CURRENCIES))
    n_items = n_items or R.randint(1, 6)
    items = []
    for _ in range(n_items):
        q = R.choice([1, 1, 2, 3, 5, 10, 12, 20, 50])
        p = round(R.choice([R.uniform(2, 60), R.uniform(60, 900)]), 2)
        items.append({"description": R.choice(sup[2]), "quantity": q, "unit_price": p, "amount": round(q * p, 2)})
    sub = round(sum(i["amount"] for i in items), 2)
    rate = tax_rate if tax_rate is not None else R.choice([0.05, 0.075, 0.10, 0.15, 0.20])
    tax = round(sub * rate, 2)
    d = date(2024, 1, 1) + timedelta(days=R.randint(0, 600))
    inv = {
        "invoice_number": number or R.choice(["INV-", "", "SI/", "B-", "2024-"]) + str(R.randint(1000, 99999)),
        "invoice_date": d.isoformat(), "supplier_name": sup[0], "supplier_address": sup[1],
        "customer_name": R.choice(CUSTOMERS), "subtotal": sub, "tax": tax, "tax_rate": rate,
        "total": round(sub + tax, 2), "currency": currency, "line_items": items,
        "expected_issues": [], "printed": {},
    }
    if "customer" in missing:
        inv["customer_name"] = None
    if "tax" in missing:  # tax-exempt document: no subtotal/tax lines printed, total only
        inv["subtotal"] = inv["tax"] = None
        inv["total"] = sub
    if "date" in missing:
        inv["invoice_date"] = None
        inv["expected_issues"].append("MISSING_FIELD")
    if error == "total":
        inv["printed"]["total"] = round(inv["total"] + R.choice([10, 25.5, 100, -40]), 2)
        inv["expected_issues"].append("TOTAL_MISMATCH")
    if error == "line":
        k = R.randrange(len(items))
        inv["printed"][f"line_{k}"] = round(items[k]["amount"] + R.choice([5, 12.5, 50]), 2)
        inv["expected_issues"] += ["LINE_ITEM_MISMATCH"]
    return inv


def truth(inv: dict, page: int) -> dict:
    """What a perfect extractor should return (the printed values, errors included)."""
    p = inv["printed"]
    items = [dict(it, amount=p.get(f"line_{k}", it["amount"])) for k, it in enumerate(inv["line_items"])]
    return {k: inv[k] for k in ("invoice_number", "invoice_date", "supplier_name", "customer_name",
                                "subtotal", "tax", "currency")} | {
        "total": p.get("total", inv["total"]), "line_items": items, "page": page,
        "expected_issues": list(inv["expected_issues"]),
        "expect_review": bool(inv["expected_issues"])}


# ---------------------------------------------------------------- formatting

def money(v: float, cur: str, with_symbol=True) -> str:
    sym, pos, style = CURRENCIES[cur]
    s = f"{v:,.2f}"
    if style == "eu":
        s = s.replace(",", "_").replace(".", ",").replace("_", ".")
    if not with_symbol:
        return s
    return f"{sym}{s}" if pos == "prefix" and sym == "$" else (f"{sym} {s}" if pos == "prefix" else f"{s} {sym}")


def fmt_date(iso: str, fmt: str) -> str:
    d = date.fromisoformat(iso)
    if fmt in ("%d/%m/%Y", "%d.%m.%Y") and d.day <= 12:
        fmt = "%d %b %Y"  # never print an ambiguous day/month: the label must be knowable
    return d.strftime(fmt)


# ---------------------------------------------------------------- PDF rendering

class Pen:
    def __init__(self, doc, fonts, size=(595, 842)):
        self.doc, self.reg, self.bold = doc, fonts[0], fonts[1]
        self.size = size
        self.new_page()

    def new_page(self):
        self.page = self.doc.new_page(width=self.size[0], height=self.size[1])
        self.y = 50

    def text(self, x, y, s, size=9.5, bold=False, right=False, center=False):
        f = self.bold if bold else self.reg
        w = fitz.get_text_length(s, fontname=f, fontsize=size)
        if right:
            x -= w
        elif center:
            x -= w / 2
        self.page.insert_text((x, y), s, fontname=f, fontsize=size)

    def line(self, y, x0=40, x1=None):
        self.page.draw_line((x0, y), (x1 or self.size[0] - 40, y), width=0.5)


def render_invoice(pen: Pen, inv: dict, layout: str):
    cur, p = inv["currency"], inv["printed"]
    num_label, tax_label = R.choice(NUMBER_LABELS), R.choice(TAX_LABELS)
    total_label, dfmt = R.choice(TOTAL_LABELS), R.choice(DATE_FORMATS)
    W = pen.size[0]
    show_sub_tax = inv["subtotal"] is not None
    po = f"PO-{R.randint(10000, 99999)}"
    due = (date.fromisoformat(inv["invoice_date"] or "2024-06-01") + timedelta(days=30)).isoformat()

    if layout == "receipt":
        cx = W / 2
        pen.text(cx, pen.y, inv["supplier_name"], 11, bold=True, center=True)
        pen.text(cx, pen.y + 14, inv["supplier_address"], 7.5, center=True)
        pen.y += 40
        pen.text(30, pen.y, f"Receipt {num_label.replace('Invoice', '').strip() or '#'} {inv['invoice_number']}", 8.5)
        if inv["invoice_date"]:
            pen.text(30, pen.y + 12, f"Date: {fmt_date(inv['invoice_date'], dfmt)}  {R.randint(8, 20):02d}:{R.randint(0, 59):02d}", 8.5)
        pen.y += 30
        pen.line(pen.y - 8, 25, W - 25)
        for k, it in enumerate(inv["line_items"]):
            pen.text(30, pen.y, it["description"][:30], 8)
            pen.text(30, pen.y + 10, f"  {it['quantity']} x {money(it['unit_price'], cur, False)}", 7.5)
            pen.text(W - 30, pen.y + 10, money(p.get(f"line_{k}", it["amount"]), cur, False), 8, right=True)
            pen.y += 24
        pen.line(pen.y - 6, 25, W - 25)
        pen.y += 8
        if show_sub_tax:
            pen.text(30, pen.y, "Subtotal", 8.5); pen.text(W - 30, pen.y, money(inv["subtotal"], cur, False), 8.5, right=True)
            pen.text(30, pen.y + 12, f"{tax_label} {inv['tax_rate'] * 100:g}%", 8.5)
            pen.text(W - 30, pen.y + 12, money(inv["tax"], cur, False), 8.5, right=True)
            pen.y += 26
        pen.text(30, pen.y, f"{total_label} {cur}", 10, bold=True)
        pen.text(W - 30, pen.y, money(p.get("total", inv["total"]), cur, False), 10, bold=True, right=True)
        pen.text(cx, pen.y + 30, "Paid by card **** " + str(R.randint(1000, 9999)), 7.5, center=True)
        pen.text(cx, pen.y + 42, "Thank you for your business!", 7.5, center=True)
        return

    # ---- A4 layouts: header
    if layout == "classic":
        pen.text(40, 60, inv["supplier_name"], 15, bold=True)
        pen.text(40, 76, inv["supplier_address"], 8.5)
        pen.text(40, 88, f"VAT Reg: {R.randint(100000000, 999999999)}", 8.5)
        pen.text(W - 40, 60, "INVOICE", 20, bold=True, right=True)
        meta = [(num_label, inv["invoice_number"])]
        if inv["invoice_date"]:
            meta.append(("Date:", fmt_date(inv["invoice_date"], dfmt)))
        meta += [("Due date:", fmt_date(due, dfmt)), ("PO Number:", po)]
        for i, (k, v) in enumerate(meta):
            pen.text(W - 190, 84 + i * 13, k, 9, bold=True)
            pen.text(W - 40, 84 + i * 13, v, 9, right=True)
        y = 150
        if inv["customer_name"]:
            pen.text(40, y, "Bill To:", 9, bold=True)
            pen.text(40, y + 13, inv["customer_name"], 9)
            pen.text(40, y + 25, f"{R.randint(1, 400)} Commerce Blvd, Suite {R.randint(1, 30)}", 8.5)
        pen.y = 215
    else:  # modern: centered title, From / To columns
        pen.text(W / 2, 55, "TAX INVOICE" if "Tax" in num_label else "INVOICE", 18, bold=True, center=True)
        pen.text(W / 2, 72, f"{num_label} {inv['invoice_number']}", 10, center=True)
        if inv["invoice_date"]:
            pen.text(W / 2, 86, f"Issued {fmt_date(inv['invoice_date'], dfmt)}  |  Payment due {fmt_date(due, dfmt)}", 8.5, center=True)
        pen.text(40, 120, "FROM", 8, bold=True)
        pen.text(40, 133, inv["supplier_name"], 10)
        pen.text(40, 146, inv["supplier_address"], 8.5)
        if inv["customer_name"]:
            pen.text(W / 2 + 20, 120, "TO", 8, bold=True)
            pen.text(W / 2 + 20, 133, inv["customer_name"], 10)
            pen.text(W / 2 + 20, 146, f"Ref: {po}", 8.5)
        pen.y = 190

    # ---- items table (continues onto new pages when long)
    cols = [40, W - 230, W - 140, W - 40]

    def header():
        pen.text(cols[0], pen.y, "Description", 9, bold=True)
        pen.text(cols[1], pen.y, "Qty", 9, bold=True, right=True)
        pen.text(cols[2], pen.y, "Unit price", 9, bold=True, right=True)
        pen.text(cols[3], pen.y, "Amount", 9, bold=True, right=True)
        pen.line(pen.y + 5)
        pen.y += 18

    header()
    for k, it in enumerate(inv["line_items"]):
        if pen.y > pen.size[1] - 120:
            pen.text(W - 40, pen.y + 10, "continued on next page", 8, right=True)
            pen.new_page()
            pen.text(40, pen.y, f"{inv['supplier_name']} - invoice {inv['invoice_number']} (continued)", 8.5)
            pen.y += 22
            header()
        pen.text(cols[0], pen.y, it["description"], 9)
        pen.text(cols[1], pen.y, f"{it['quantity']}", 9, right=True)
        pen.text(cols[2], pen.y, money(it["unit_price"], cur, False), 9, right=True)
        pen.text(cols[3], pen.y, money(p.get(f"line_{k}", it["amount"]), cur, False), 9, right=True)
        pen.y += 15
    pen.line(pen.y - 6)
    pen.y += 10
    if show_sub_tax:
        pen.text(W - 190, pen.y, "Subtotal", 9.5); pen.text(W - 40, pen.y, money(inv["subtotal"], cur), 9.5, right=True)
        pen.text(W - 190, pen.y + 14, f"{tax_label} ({inv['tax_rate'] * 100:g}%)", 9.5)
        pen.text(W - 40, pen.y + 14, money(inv["tax"], cur), 9.5, right=True)
        pen.y += 30
    else:
        pen.text(W - 190, pen.y, "Tax exempt supply", 8.5)
        pen.y += 16
    pen.text(W - 190, pen.y, total_label, 11, bold=True)
    pen.text(W - 40, pen.y, money(p.get("total", inv["total"]), cur), 11, bold=True, right=True)
    foot = pen.size[1] - 60
    pen.text(40, foot, f"Payment terms: 30 days. IBAN GB{R.randint(10, 99)} NWBK {R.randint(1000, 9999)} "
                       f"{R.randint(1000, 9999)} {R.randint(1000, 9999)}  Swift NWBKGB2L", 7.5)
    pen.text(40, foot + 11, f"Questions? accounts@{inv['supplier_name'].split()[0].lower()}.example  |  Ref {po}", 7.5)


def pdf_with(invoices_layouts, size=(595, 842)):
    """Render invoices (each starting on a new page). Returns (fitz doc, [start page per invoice])."""
    doc = fitz.open()
    fonts = R.choice(FONTS)
    starts = []
    for inv, layout in invoices_layouts:
        starts.append(doc.page_count)  # 0-based index of the page this invoice starts on
        pen = Pen(doc, fonts, size if layout != "receipt" else (300, 360 + 24 * len(inv["line_items"])))
        render_invoice(pen, inv, layout)
    return doc, starts


# ---------------------------------------------------------------- degradation

def raster(doc, page_no, dpi):
    pix = doc.load_page(page_no).get_pixmap(dpi=dpi)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def scanify(img: Image.Image, level=1.0) -> Image.Image:
    g = np.array(img.convert("L")).astype(np.float32)
    g += np.random.default_rng(R.randint(0, 10**6)).normal(0, 8 * level, g.shape)
    g = np.clip(g, 0, 255).astype(np.uint8)
    out = Image.fromarray(g).rotate(R.uniform(-1.5, 1.5) * level, fillcolor=255, expand=False)
    return out.filter(ImageFilter.GaussianBlur(0.4 * level))


def photoify(img: Image.Image, poor=False) -> Image.Image:
    a = np.array(img).astype(np.float32)
    h, w = a.shape[:2]
    # uneven lighting: darker towards one corner
    yy, xx = np.mgrid[0:h, 0:w]
    shade = 1 - 0.35 * ((xx / w) * 0.6 + (yy / h) * 0.4) * (1.6 if poor else 1)
    a = np.clip(a * shade[..., None] + np.array([8, 4, -6]), 0, 255)
    # put the paper on a desk and apply a slight perspective tilt
    pad = int(0.06 * w)
    canvas = np.full((h + 2 * pad, w + 2 * pad, 3), (96, 84, 72), np.float32)
    canvas[pad:pad + h, pad:pad + w] = a
    H, W = canvas.shape[:2]
    j = 0.03 * W
    src = np.float32([[0, 0], [W, 0], [W, H], [0, H]])
    dst = np.float32([[R.uniform(0, j), R.uniform(0, j)], [W - R.uniform(0, j), R.uniform(0, j)],
                      [W - R.uniform(0, j), H - R.uniform(0, j)], [R.uniform(0, j), H - R.uniform(0, j)]])
    warped = cv2.warpPerspective(canvas, cv2.getPerspectiveTransform(src, dst), (W, H),
                                 borderValue=(96, 84, 72))
    out = Image.fromarray(warped.astype(np.uint8)).rotate(R.uniform(-3, 3), fillcolor=(96, 84, 72))
    out = out.filter(ImageFilter.GaussianBlur(1.6 if poor else 0.7))
    if poor:
        out = out.resize((out.width // 2, out.height // 2))
    return out


def jpeg(img: Image.Image, quality: int) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def images_to_pdf(images, path):
    out = fitz.open()
    for im in images:
        data = jpeg(im, 70)
        page = out.new_page(width=595, height=595 * im.height / im.width)
        page.insert_image(page.rect, stream=data)
    out.save(path)


# ---------------------------------------------------------------- dataset

def add(file, category, expect, invoices=(), note=""):
    documents.append({"file": file, "category": category, "expect": expect,
                      "invoices": list(invoices), "note": note})


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for f in OUT.iterdir():
        f.unlink()
    ledger_pool = []  # (invoice, file) pairs that the AP ledgers will reference

    def keep(inv, file):
        ledger_pool.append((inv, file))
        return inv

    # 1) digital PDFs: single invoices, varied layouts and conditions
    variants = [dict(), dict(), dict(), dict(missing=("customer",)), dict(missing=("tax",)),
                dict(error="total"), dict(error="line"), dict(currency="EUR"), dict(currency="BDT"),
                dict(missing=("date",)), dict(n_items=8), dict(currency="GBP")]
    for i, v in enumerate(variants):
        inv = make_invoice(**v)
        doc, starts = pdf_with([(inv, R.choice(["classic", "modern"]))])
        name = f"digital_{i:02d}.pdf"
        doc.save(OUT / name)
        add(name, "digital_pdf", "invoices", [truth(keep(inv, name), 1)], note=str(v or "clean"))

    # 2) receipts (narrow page)
    for i in range(3):
        inv = make_invoice(n_items=R.randint(2, 5), missing=("customer",), currency="USD")
        doc, _ = pdf_with([(inv, "receipt")])
        name = f"receipt_{i:02d}.pdf"
        doc.save(OUT / name)
        add(name, "receipt_pdf", "invoices", [truth(inv, 1)])

    # 3) multi-invoice PDFs (3 invoices each, one with a blank separator page)
    for i in range(2):
        invs = [make_invoice() for _ in range(3)]
        doc, starts = pdf_with([(inv, R.choice(["classic", "modern"])) for inv in invs])
        if i == 1:
            doc.insert_page(1)  # blank page between invoice 1 and 2
            starts = [0, 2, 3]
        name = f"batch_{i:02d}.pdf"
        doc.save(OUT / name)
        add(name, "multi_invoice_pdf", "invoices", [truth(inv, s + 1) for inv, s in zip(invs, starts)])

    # 4) long invoice spanning pages
    inv = make_invoice(n_items=60)
    doc, _ = pdf_with([(inv, "classic")])
    doc.save(OUT / "long_invoice.pdf")
    add("long_invoice.pdf", "multi_page_invoice", "invoices", [truth(inv, 1)], note=f"{doc.page_count} pages")

    # 5) scanned PDFs (image only)
    scan_src = []
    for i in range(6):
        inv = make_invoice(error="total" if i == 3 else None)
        doc, _ = pdf_with([(inv, R.choice(["classic", "modern"]))])
        name = f"scan_{i:02d}.pdf"
        images_to_pdf([scanify(raster(doc, 0, R.choice([150, 200])))], OUT / name)
        add(name, "scanned_pdf", "invoices", [truth(keep(inv, name), 1)])
        scan_src.append((inv, doc))

    # 6) phone photos (JPG), 2 deliberately poor
    for i in range(6):
        poor = i >= 4
        inv = make_invoice(n_items=R.randint(1, 4))
        layout = R.choice(["classic", "modern", "receipt"])
        doc, _ = pdf_with([(inv, layout)])
        if layout == "receipt":
            inv["customer_name"] = None  # the receipt layout prints no customer (label bug found in eval)
        name = f"photo_{i:02d}{'_poor' if poor else ''}.jpg"
        (OUT / name).write_bytes(jpeg(photoify(raster(doc, 0, 130 if not poor else 110), poor), 35 if poor else 60))
        add(name, "photo_poor" if poor else "photo", "invoices", [truth(inv, 1)])

    # 7) PNG screenshots and TIFF (one multi-page)
    for i in range(3):
        inv = make_invoice()
        doc, _ = pdf_with([(inv, "modern")])
        name = f"image_{i:02d}.png"
        raster(doc, 0, 110).save(OUT / name)
        add(name, "png", "invoices", [truth(inv, 1)])
    invs = [make_invoice(n_items=2) for _ in range(2)]
    doc, starts = pdf_with([(inv, "classic") for inv in invs])
    frames = [scanify(raster(doc, s, 150), 0.6) for s in starts]
    frames[0].save(OUT / "fax_batch.tiff", save_all=True, append_images=frames[1:], compression="tiff_deflate")
    add("fax_batch.tiff", "tiff", "invoices", [truth(inv, s + 1) for inv, s in zip(invs, starts)], note="2-page TIFF")

    # 8) duplicate: the scan of digital_00 resubmitted as a photo
    dup_inv, dup_file = ledger_pool[0]
    doc, _ = pdf_with([(dup_inv, "classic")])
    (OUT / "resubmitted_photo.jpg").write_bytes(jpeg(photoify(raster(doc, 0, 140)), 65))
    gt = truth(dup_inv, 1)
    gt["expected_issues"] += ["DUPLICATE_INVOICE"]
    gt["expect_review"] = True
    add("resubmitted_photo.jpg", "photo", "invoices", [gt], note=f"duplicate of {dup_file}")
    for d in documents:
        if d["file"] == dup_file:
            d["invoices"][0]["expected_issues"].append("DUPLICATE_INVOICE")
            d["invoices"][0]["expect_review"] = True

    # 9) AP ledgers referencing invoices above: most match, some mismatch (cross-verification)
    refs = [p for p in ledger_pool if p[0]["total"] is not None and p[0]["subtotal"] is not None
            and not p[0]["printed"] and p[0]["invoice_date"]]
    R.shuffle(refs)
    header_sets = [
        {"invoice_number": "Invoice No", "invoice_date": "Invoice Date", "supplier_name": "Vendor",
         "customer_name": "Customer", "subtotal": "Net", "tax": "Tax", "total": "Gross", "currency": "Currency"},
        {"invoice_number": "Bill #", "invoice_date": "Posted", "supplier_name": "Payee",
         "customer_name": "Entity", "subtotal": "Amount excl.", "tax": "VAT amt", "total": "Amount incl.", "currency": "CCY"},
    ]

    def ledger_rows(pairs, headers, mismatch_every):
        rows, gts = [], []
        for k, (inv, src) in enumerate(pairs):
            total = inv["total"]
            expect = "CROSS_VERIFIED"
            if mismatch_every and k % mismatch_every == mismatch_every - 1:
                total = round(total + R.choice([15, 99.99, 250]), 2)  # keyed in wrong
                expect = "CROSS_MISMATCH"
            row = {headers["invoice_number"]: inv["invoice_number"],
                   headers["invoice_date"]: pd.Timestamp(inv["invoice_date"]),
                   headers["supplier_name"]: inv["supplier_name"], headers["customer_name"]: inv["customer_name"],
                   headers["subtotal"]: inv["subtotal"], headers["tax"]: inv["tax"],
                   headers["total"]: total, headers["currency"]: inv["currency"]}
            rows.append(row)
            g = {k2: inv[k2] for k2 in ("invoice_number", "invoice_date", "supplier_name", "customer_name",
                                        "subtotal", "tax", "currency")}
            g |= {"total": total, "line_items": [], "page": 1, "cross_with": src, "expect_cross": expect,
                  "expected_issues": [expect] + (["TOTAL_MISMATCH"] if expect == "CROSS_MISMATCH" else []),
                  "expect_review": expect == "CROSS_MISMATCH"}
            gts.append(g)
            # the source document's invoice should get the same cross-check result
            for d in documents:
                for gi in d["invoices"]:
                    if d["file"] == src and gi["invoice_number"] == inv["invoice_number"]:
                        gi["expected_issues"].append(expect)
                        gi["expect_review"] = gi["expect_review"] or expect == "CROSS_MISMATCH"
        return rows, gts

    rows, gts = ledger_rows(refs[:6], header_sets[0], mismatch_every=3)
    with pd.ExcelWriter(OUT / "ap_ledger_q1.xlsx") as w:
        pd.DataFrame(rows).to_excel(w, sheet_name="AP Ledger", index=False)
        pd.DataFrame({"Notes": ["Exported from ERP", "Do not edit"]}).to_excel(w, sheet_name="README", index=False)
    add("ap_ledger_q1.xlsx", "xlsx", "invoices", gts, note="2 sheets, 1 non-invoice")

    rows, gts = ledger_rows(refs[6:10], header_sets[1], mismatch_every=4)
    pd.DataFrame(rows).to_excel(OUT / "payables_export.xlsx", index=False)
    add("payables_export.xlsx", "xlsx", "invoices", gts, note="non-standard headers")

    # line-item level CSV (EU format, semicolons) with invoices that exist nowhere else
    csv_rows, gts = [], []
    for _ in range(3):
        inv = make_invoice(currency="EUR", n_items=R.randint(1, 3))
        for it in inv["line_items"]:
            csv_rows.append({"Rechnung": inv["invoice_number"], "Datum": inv["invoice_date"],
                             "Lieferant": inv["supplier_name"], "Kunde": inv["customer_name"],
                             "Artikel": it["description"], "Menge": it["quantity"],
                             "Einzelpreis": money(it["unit_price"], "EUR", False),
                             "Betrag": money(it["amount"], "EUR", False),
                             "Netto": money(inv["subtotal"], "EUR", False), "MwSt": money(inv["tax"], "EUR", False),
                             "Brutto": money(inv["total"], "EUR", False), "Waehrung": "EUR"})
        gts.append(truth(inv, 1))
    pd.DataFrame(csv_rows).to_csv(OUT / "eu_lines.csv", sep=";", index=False)
    add("eu_lines.csv", "csv", "invoices", gts, note="German headers, 1.234,56 numbers, line-item rows")

    # 10) documents that are NOT invoices
    doc = fitz.open()
    pg = doc.new_page()
    pg.insert_text((60, 80), "Northwind Traders Ltd\n14 Mill Lane, Leeds\n\nDear Accounts Team,\n\n"
                   "Thank you for your order PO-55821 dated 3 March 2024. We confirm that delivery of\n"
                   "12 office chairs is scheduled for next week. Our updated price list for 2024 shows\n"
                   "chairs at 249.00 GBP each. An invoice will follow after delivery.\n\nKind regards,\n"
                   "Sarah Lin, Sales", fontname="helv", fontsize=10.5)
    doc.save(OUT / "letter.pdf")
    add("letter.pdf", "non_invoice", "no_invoices", note="business letter with amounts")
    doc = fitz.open()
    pg = doc.new_page()
    pg.insert_text((60, 80), "PACKING LIST    Shipment SH-20931\nShip to: Initech Ltd\n\nItem            Qty   Weight\n"
                   "Laptop 14in      10   18.5 kg\nUSB-C dock       10    4.2 kg\nNetwork switch    2    6.0 kg\n\n"
                   "Packed by: J. Moreno", fontname="cour", fontsize=10)
    raster(doc, 0, 120).save(OUT / "packing_list.png")
    add("packing_list.png", "non_invoice", "no_invoices", note="packing list, no prices")

    # 11) corrupted / invalid files
    data = (OUT / "digital_00.pdf").read_bytes()
    (OUT / "corrupt_truncated.pdf").write_bytes(data[: len(data) // 3])
    add("corrupt_truncated.pdf", "corrupted", "reject")
    (OUT / "corrupt_not_an_image.jpg").write_bytes(b"This file was renamed from .txt by mistake\n")
    add("corrupt_not_an_image.jpg", "corrupted", "reject")
    (OUT / "corrupt_zip.xlsx").write_bytes(b"PK\x03\x04" + bytes(R.getrandbits(8) for _ in range(400)))
    add("corrupt_zip.xlsx", "corrupted", "reject")

    for d in documents:  # dedupe issue codes, keep order
        for g in d["invoices"]:
            g["expected_issues"] = list(dict.fromkeys(g["expected_issues"]))
    (OUT / "labels.json").write_text(json.dumps({"seed": SEED, "documents": documents}, indent=1, default=str))
    n_inv = sum(len(d["invoices"]) for d in documents)
    print(f"{len(documents)} documents, {n_inv} labeled invoices -> {OUT}")


if __name__ == "__main__":
    main()
