"""Generate sample invoices for demos / smoke tests.

  python scripts/make_samples.py OUT_DIR
"""
import sys
from pathlib import Path

import fitz
import pandas as pd
from PIL import Image, ImageDraw, ImageFilter, ImageFont


def invoice_lines(num, date, supplier, customer, items, tax_rate=0.1, total_override=None,
                  currency="USD"):
    sub = sum(q * p for _, q, p in items)
    tax = round(sub * tax_rate, 2)
    total = total_override if total_override is not None else sub + tax
    lines = [supplier.upper(), "12 Harbour Road, Dhaka", "", f"INVOICE  #{num}",
             f"Date: {date}", f"Bill To: {customer}", "",
             f"{'Description':<28}{'Qty':>5}{'Unit':>12}{'Amount':>12}"]
    lines += [f"{d:<28}{q:>5}{p:>12,.2f}{q * p:>12,.2f}" for d, q, p in items]
    lines += ["", f"{'Subtotal':>45}{sub:>12,.2f}", f"{'Tax 10%':>45}{tax:>12,.2f}",
              f"{'TOTAL ' + currency:>45}{total:>12,.2f}"]
    return lines, sub, tax, total


INVOICES = [
    dict(num="INV-2024-0101", date="2024-03-15", supplier="Acme Supplies Ltd",
         customer="Globex Corporation", items=[("Steel bolts M8", 200, 0.75), ("Hex nuts M8", 200, 0.25)]),
    dict(num="INV-2024-0102", date="2024-03-18", supplier="Acme Supplies Ltd",
         customer="Globex Corporation", items=[("Welding rods", 10, 12.5)]),
    # scanned, with a deliberate total error (should be 1,452.00)
    dict(num="BX-7781", date="2024-04-02", supplier="Bengal Paper Mills",
         customer="Initech Ltd", items=[("A4 paper ream", 120, 9.5), ("Envelopes box", 30, 6.0)],
         total_override=1500.00),
]


def font(size):
    for f in ("DejaVuSansMono.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def main(out: Path):
    out.mkdir(parents=True, exist_ok=True)

    # 1) multi-invoice digital PDF (2 invoices + a blank page)
    doc = fitz.open()
    for spec in INVOICES[:2]:
        lines, *_ = invoice_lines(**spec)
        doc.new_page().insert_text((50, 60), "\n".join(lines), fontname="cour", fontsize=10)
    doc.new_page()
    doc.save(out / "acme_invoices.pdf")

    # 2) noisy scan of invoice 3
    lines, *_ = invoice_lines(**INVOICES[2])
    img = Image.new("L", (1240, 900), 255)
    ImageDraw.Draw(img).multiline_text((60, 60), "\n".join(lines), fill=0, font=font(22), spacing=10)
    img = img.rotate(1.5, fillcolor=255).filter(ImageFilter.GaussianBlur(0.8))
    img.save(out / "bengal_scan.jpg", quality=55)

    # 3) ledger: 0101 matches, 0102 has the wrong amount, BX-7781 is recorded correctly
    rows = []
    for spec, total in zip(INVOICES, (None, 150.00, None)):
        _, sub, tax, t = invoice_lines(**{**spec, "total_override": None})
        rows.append({"Invoice No": spec["num"], "Invoice Date": spec["date"], "Vendor": spec["supplier"],
                     "Customer": spec["customer"], "Subtotal": sub, "Tax": tax,
                     "Total": total if total is not None else t, "Currency": "USD"})
    with pd.ExcelWriter(out / "ap_ledger.xlsx") as w:
        pd.DataFrame(rows).to_excel(w, sheet_name="AP Ledger", index=False)
        pd.DataFrame({"Note": ["Exported from ERP"]}).to_excel(w, sheet_name="Info", index=False)

    print("\n".join(str(p) for p in sorted(out.iterdir())))


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "samples"))
