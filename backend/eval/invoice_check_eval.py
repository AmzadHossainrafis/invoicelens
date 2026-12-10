"""Measure the invoice check (app/ai/classifier.py) with the real model.

  docker compose run --rm --no-deps api python eval/invoice_check_eval.py [dataset ...]

Runs text extraction and the check only: no database, no field extraction. Two questions:
- Is any real invoice stopped? (must be 0: users can't override the check)
- How many documents that aren't invoices are stopped?

Documents: the hard cases written below, each as a digital PDF and as a scan, plus the PDFs and
images of the labelled sets (default: dataset, heldout and newset). Spreadsheets and damaged
files are left out: they don't go through this check first. One Gemini call per document, two
for a scan that isn't an invoice.
"""
import json
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import fitz

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.ai import classifier  # noqa: E402
from app.ai.classifier import check_invoice  # noqa: E402
from app.extraction import extract  # noqa: E402
from app.extraction.render import render_page  # noqa: E402

HERE = Path(__file__).parent

NOT_INVOICES = {
    "purchase_order": """GLOBEX CORPORATION\nPURCHASE ORDER\nPO Number: PO-55821      Date: 3 March 2024
Supplier: Northwind Traders Ltd, 14 Mill Lane, Leeds\nBill to: Globex Corporation, Accounts Payable
Item                 Qty   Unit price   Amount\nOffice chair          12       249.00   2,988.00
Desk lamp             10        35.00     350.00\nSubtotal 3,338.00\nVAT 20% 667.60\nTotal USD 4,005.60
Payment terms: 30 days from receipt of invoice. Quote this PO number on your invoice.\nAuthorised by: H. Scorpio""",
    "quotation": """BRIGHTLINE ELECTRICAL SUPPLIES\nQUOTATION Q-2024-118      Date: 12 Apr 2024\nPrepared for: Initech Ltd
LED panel 60x60      40 x 28.50    1,140.00\nCircuit breaker 32A  10 x 14.00      140.00
Subtotal 1,280.00\nSales tax 105.60\nTotal 1,385.60 USD\nThis quotation is valid for 30 days. To accept, sign and return this page.""",
    "estimate": """Rivera Plumbing - ESTIMATE No. 331\nCustomer: J. Moreno, 5 Elm Street\nReplace boiler, estimated labour 8 h x 60.00 = 480.00
Parts (approx.) 1,150.00\nEstimated total: 1,630.00 EUR\nThe final price may vary. Work starts once you approve this estimate.""",
    "delivery_note": """SUMMIT LOGISTICS INC.\nDELIVERY NOTE DN-90211\nInvoice no: INV-7781 (sent separately)\nDeliver to: Umbrella Health Partners
Item               Ordered  Delivered\nLaptop 14in             10         10\nUSB-C dock              10          8\nReceived in good condition. Signature: ____________""",
    "order_confirmation": """Pacific Coast IT Solutions\nOrder confirmation #SO-40013\nHi Wayne Enterprises, thanks for your order!
Network switch 24-port   2 x 310.00   620.00\nOrder total: 620.00 USD\nWe will send your invoice when the goods ship. No payment is needed now.""",
    "bank_statement": """FIRST CITY BANK\nACCOUNT STATEMENT  1 Jan 2024 - 31 Jan 2024\nAccount holder: Acme Holdings plc   Account no: 0091 4472
Date     Description                     Paid out   Paid in    Balance\n02 Jan   Opening balance                                     12,400.00
05 Jan   Invoice 4471 Northwind           1,200.00             11,200.00\n17 Jan   Customer payment                         3,050.00   14,250.00
31 Jan   Account fee                         12.00             14,238.00""",
    "remittance_advice": """GLOBEX CORPORATION - REMITTANCE ADVICE\nTo: Northwind Traders Ltd\nWe have today paid the following invoices by bank transfer:
INV-2024-0101   220.00\nINV-2024-0102   415.50\nTotal paid 635.50 GBP   Payment date 30 Apr 2024""",
    "payslip": """Meghna Paper & Stationery - PAYSLIP\nEmployee: R. Karim   Employee no: 118   Period: March 2024
Basic pay 45,000.00\nHouse allowance 12,000.00\nTax deducted 3,500.00\nNet pay BDT 53,500.00""",
    "contract": """SERVICE AGREEMENT\nThis agreement is made on 1 February 2024 between Alpenblick Software GmbH ("Supplier") and Stark Industrial Group ("Client").
1. Services. The Supplier shall provide support for the software.\n2. Fees. The Client shall pay EUR 2,000.00 per month plus VAT, within 30 days of each invoice.
3. Term. Twelve months, then terminable on 60 days' notice.\nSigned: ________________   ________________""",
    "letter": """Northwind Traders Ltd\n14 Mill Lane, Leeds\n\nDear Accounts Team,\n\nThank you for your order PO-55821. We confirm that delivery of 12 office chairs
at 249.00 GBP each is scheduled for next week. An invoice will follow after delivery.\n\nKind regards,\nSarah Lin, Sales""",
    "resume": """JANE DOE\nSenior Accountant - jane@example.test\n\nEXPERIENCE\n2019-2024  Accounts payable lead, Wayne Enterprises
Processed 2,000 invoices a month and cut the average payment time by 40%.\n2015-2019  Junior accountant, Initech Ltd\n\nEDUCATION\nBSc Accounting, 2015\n\nSKILLS\nExcel, SAP, VAT returns""",
    "report": """QUARTERLY SALES REPORT  Q1 2024\nTotal revenue grew 12% to USD 4.2m. Gross margin was 38%.\nRegion    Revenue     Change
North     1,900,000    +8%\nSouth     2,300,000   +16%\nOutlook: we expect growth to continue in the second quarter.""",
    "price_list": """Greenleaf Cleaning Services - PRICE LIST 2024\nOffice cleaning (monthly)   180.00\nWindow cleaning             45.00\nCarpet shampoo             95.00\nAll prices in GBP, excluding VAT. Call us for a booking.""",
    "meeting_notes": """Meeting notes, 14 May\nPresent: Ana, Raj, Lee\n- Budget: 5,000 for the new laptops, Raj to ask for quotes\n- Two supplier invoices are overdue, Lee to chase\n- Next meeting on Tuesday at 10:00 in room 4""",
    "timesheet": """TIMESHEET   Week ending 10 May 2024\nEmployee: L. Chen     Client: Tyrell Manufacturing\nMon 8.0  Tue 7.5  Wed 8.0  Thu 8.0  Fri 6.0\nTotal hours: 37.5     Approved by: __________""",
    "source_code": """def total(invoice):\n    # sum of the invoice lines, plus tax\n    subtotal = sum(i.amount for i in invoice.items)\n    return subtotal + invoice.tax\n\nclass Invoice:\n    number = None\n    total_due = 0.0""",
}

INVOICES = {
    "utility_bill": """CITY POWER & WATER\nAccount 20-771-9    Billing period 1-31 March 2024\nMr T. Anderson, 12 Oak Road
Electricity used 310 kWh       46.50\nStanding charge                 8.20\nVAT 5%                          2.74\nAmount due by 20 April: GBP 57.44""",
    "phone_bill": """TeleNova   Your monthly bill\nCustomer no. 881200   Date 02.05.2024\nMobile plan L   29,99\nRoaming   4,10\nTo pay: 34,09 EUR\nWe will collect this amount by direct debit on 15.05.2024.""",
    "proforma": """RIVERA PRINT STUDIO\nPROFORMA INVOICE PF-209    Date: 2024-06-02\nBill to: Bluth Property Co.\nBrochure tri-fold (1000)  1 x 480.00  480.00\nTotal 480.00 EUR\nPlease pay in advance. The final invoice follows on delivery.""",
    "credit_note": """HARBOURVIEW CATERING CO.\nCREDIT NOTE CN-0042   Date: 9 Jan 2024\nRe: invoice HC-1180   Customer: Soylent Foods Ltd\nPastry platter returned   -60.00\nVAT -12.00\nTotal credited -72.00 EUR""",
    "lawyer_fee_note": """KELLER & PARTNERS, Attorneys at law\n\nDear Mr Wayne,\n\nFor our professional services in the matter of Wayne v. Falcone, January to March 2024,
we ask you to transfer our fee of EUR 3,200.00 plus 19% VAT (EUR 608.00), EUR 3,808.00 in total,\nto the account below within 14 days.\n\nYours sincerely, Dr. A. Keller""",
    "german": """Alpenblick Software GmbH\nLeopoldstrasse 88, 80802 Muenchen\nRechnung Nr. 2024-311    Datum: 15.04.2024\nAn: Stark Industrial Group
Jahreslizenz Pro   1   1.200,00\nZwischensumme 1.200,00 EUR\nMwSt 19% 228,00 EUR\nGesamtbetrag 1.428,00 EUR""",
    "spanish": """Estudio Rivera S.L.   Calle Mayor 21, Madrid\nFACTURA 118/24   Fecha: 03/05/2024\nCliente: Globex Corporation\nTarjetas de visita (500)   45,00\nIVA 21%   9,45\nTOTAL   54,45 EUR""",
    "till_receipt": """CORNER CAFE\n22/02/24 08:41  Till 2\n2 Latte         7.00\n1 Croissant     2.80\nTOTAL           9.80\nVISA ****1881   9.80\nThank you!""",
    "taxi_receipt": """GREEN CAB 4471\nTrip 12 Mar 2024 23:10-23:32\nFare 18.40  Tip 3.00\nPaid 21.40 card\nDriver: 8812""",
    "invoice_with_po_and_packing": """SUMMIT LOGISTICS INC.\nINVOICE / PACKING SLIP\nYour purchase order: PO-5521   Quotation ref: Q-18\nInvoice no. SL-9001   8 June 2024\nShip to / bill to: Acme Holdings plc
Pallet freight   2 x 400.00   800.00\nTotal due USD 800.00""",
    "no_word_invoice": """Welsh Valley Window Cleaners\n\nTo Mrs Jones, 4 Hill View\n\nCleaning all windows, 6 May      35.00\nGutters                          20.00\n                                 55.00\n\nBank: 20-11-09  44551122. Many thanks, Dai""",
    "paid_rent": """RENT RECEIPT No 77\nReceived from: S. Ahmed\nThe sum of BDT 22,000 (twenty-two thousand) for rent of House 12, Road 5, month of May 2024\nSigned: M. Hossain (landlord)""",
    "subscription": """Streamly\nYour payment was successful\nOrder 8GH-22   14 July 2024\nPremium monthly   USD 12.99\nSales tax   USD 1.07\nTotal   USD 14.06\nCharged to Mastercard ending 4401""",
    "cover_letter_then_invoice": ["""Dear customer,\n\nThank you for choosing Greenleaf Cleaning Services. Please find our documents enclosed.\nWe look forward to working with you again.\n\nKind regards,\nThe Greenleaf team""",
                                  """GREENLEAF CLEANING SERVICES\nInvoice #GL-311   Date: 2024-05-01\nTo: Umbrella Health Partners\nOffice cleaning (monthly)   180.00\nVAT 36.00\nTOTAL GBP 216.00"""],
    "invoice_page_9_of_12": [*[f"Maintenance manual, chapter {i}\n\nSwitch the pump off before you open the housing.\nCheck the seal and replace it every {i} months." for i in range(1, 9)],
                             """PUMPWORKS LTD\nInvoice No. PW-6610   Date: 2 Feb 2024\nBill to: Tyrell Manufacturing\nSeal kit  4 x 22.00   88.00\nVAT 17.60\nTotal 105.60 GBP""",
                             *[f"Maintenance manual, chapter {i}\n\nGrease the bearing and write the date in the log." for i in range(9, 12)]],
}


def write_cases(out: Path) -> list[tuple[str, Path, bool]]:
    cases = []
    for group, is_invoice in ((NOT_INVOICES, False), (INVOICES, True)):
        for name, body in group.items():
            doc = fitz.open()
            for text in [body] if isinstance(body, str) else body:
                doc.new_page().insert_text((50, 70), text, fontname="helv", fontsize=10)
            digital = out / f"{name}.pdf"
            doc.save(digital)
            cases.append((f"{name} (digital)", digital, is_invoice))
            scan = fitz.open()  # the same pages as images: no text layer, so they go through OCR
            for p in doc:
                pix = p.get_pixmap(dpi=110)
                scan.new_page(width=p.rect.width, height=p.rect.height).insert_image(p.rect, pixmap=pix)
            path = out / f"{name}_scan.pdf"
            scan.save(path)
            cases.append((f"{name} (scan)", path, is_invoice))
    return cases


def labelled(name: str) -> list[tuple[str, Path, bool]]:
    root = HERE / name
    docs = json.loads((root / "labels.json").read_text())["documents"]
    return [(f"{name}/{d['file']}", root / d["file"], d["expect"] == "invoices") for d in docs
            if d["expect"] != "reject" and Path(d["file"]).suffix in (".pdf", ".png", ".jpg", ".tiff")]


def run(case):
    name, path, is_invoice = case
    kind = "pdf" if path.suffix == ".pdf" else "image"
    pages = [p for p in extract(path) if (p.quality or {}).get("grade") != "blank"]
    try:
        r = check_invoice(pages, lambda n, w: render_page(path, kind, n, w, "JPEG"))
    except Exception as e:  # noqa: BLE001  as in production, a failed check stops nothing
        return name, is_invoice, None, f"{type(e).__name__}: {e}"[:160]
    return name, is_invoice, r, None


def main():
    calls = Counter()
    real = classifier.generate_json

    def counted(prompt, *a, **k):
        calls["text" if isinstance(prompt, str) else "images"] += 1
        return real(prompt, *a, **k)
    classifier.generate_json = counted

    with tempfile.TemporaryDirectory() as tmp:
        cases = write_cases(Path(tmp))
        for name in sys.argv[1:] or ["dataset", "heldout", "newset"]:
            cases += labelled(name)
        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(run, cases))

    n = Counter()
    for name, is_invoice, r, err in results:
        n["invoices" if is_invoice else "others"] += 1
        if r is None:
            n["not checked"] += 1
            print(f"  NOT CHECKED       {name}: {err}")
            continue
        n["stopped invoices"] += is_invoice and r.stops
        n["stopped others"] += (not is_invoice) and r.stops
        if is_invoice == r.stops:
            print(f"  {'INVOICE STOPPED' if is_invoice else 'let through    '}   {name}: {r.document_type}, "
                  f"contains_invoice={r.contains_invoice}, {r.confidence:.2f}")
    sure = sorted(r.confidence for _, inv, r, _ in results if r and not inv and not r.contains_invoice)
    print(f"\nInvoices wrongly stopped:   {n['stopped invoices']} of {n['invoices']}")
    print(f"Non-invoices stopped:       {n['stopped others']} of {n['others']}")
    print(f"Not checked (check failed): {n['not checked']}")
    print(f"Confidence when the answer is no, and right: {sure[:3]} (lowest) ... {sure[-1:]}")
    print(f"Gemini calls: {calls['text']} text, {calls['images']} with images")
    return 1 if n["stopped invoices"] else 0


if __name__ == "__main__":
    sys.exit(main())
