"""Guardrails: corrupted files are refused at upload, image quality is graded with OpenCV."""
import io
import zipfile
from pathlib import Path

import cv2
import fitz
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from app import tasks
from app.extraction import ExtractionError, extract
from app.extraction.integrity import check_file
from app.extraction.quality import assess
from app.models import Document, DocumentPage
from app.validation import needs_review, validate_invoice

DATASET = Path(__file__).resolve().parents[1] / "eval" / "dataset"
LINES = ["ACME SUPPLIES LTD", "INVOICE #INV-7781", "Date: 2024-03-15", "Bill To: Globex Corp",
         "Steel bolts   2 x 50.00   100.00", "Subtotal 100.00", "Tax 10.00", "Total USD 110.00"]


def text_image(w=1240, h=1754) -> Image.Image:
    img = Image.new("L", (w, h), 255)
    ImageDraw.Draw(img).multiline_text((80, 80), "\n".join(LINES * 3), fill=0,
                                       font=ImageFont.load_default(size=34), spacing=18)
    return img


def gray(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("L"))


# ---------- image quality: calibration anchors from the evaluation set ----------

@pytest.mark.parametrize("name,grade", [
    ("photo_00.jpg", "good"), ("photo_01.jpg", "good"), ("image_00.png", "good"),
    ("packing_list.png", "good"),  # sparse page: little writing is not low contrast
    ("photo_04_poor.jpg", "poor"), ("photo_05_poor.jpg", "poor"),
])
def test_dataset_images_keep_their_grade(name, grade):
    q = assess(Image.open(DATASET / name))
    assert q.grade == grade, (q.problems, q.metrics)


def test_poor_photo_says_why():
    q = assess(Image.open(DATASET / "photo_04_poor.jpg"))
    assert q.problems == ["blurry or out of focus"]


@pytest.mark.parametrize("damage,grade,problem", [
    (lambda g: cv2.GaussianBlur(g, (31, 31), 0), "unusable", "too blurry"),
    (lambda g: cv2.GaussianBlur(g, (15, 15), 0), "poor", "blurry"),
    (lambda g: (g * 0.12).astype(np.uint8), "unusable", "far too dark"),
    (lambda g: (g * 0.25).astype(np.uint8), "poor", "too dark"),
    (lambda g: (g * 0.05 + 240 * 0.95).astype(np.uint8), "unusable", "washed out"),
    (lambda g: (g * 0.15 + 230 * 0.85).astype(np.uint8), "poor", "low contrast"),
    (lambda g: cv2.resize(g, (200, 274)), "unusable", "too small"),
    (lambda g: cv2.resize(g, (380, 520)), "poor", "low resolution"),
    (lambda g: np.full_like(g, 255), "blank", "blank"),
    (lambda g: np.zeros_like(g), "blank", "blank"),
])
def test_damaged_photo_grades(damage, grade, problem):
    q = assess(damage(gray(DATASET / "photo_00.jpg")))
    assert q.grade == grade and any(problem in p for p in q.problems), (q.problems, q.metrics)


# ---------- upload integrity check ----------

@pytest.fixture
def pdf(tmp_path) -> Path:
    doc = fitz.open()
    for _ in range(2):
        doc.new_page().insert_text((50, 60), "\n".join(LINES), fontsize=10)
    p = tmp_path / "ok.pdf"
    doc.save(p)
    return p


def write(tmp_path, name, data: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(data)
    return p


def refused(path, reason: str):
    with pytest.raises(ExtractionError) as e:
        check_file(path)
    assert reason.lower() in str(e.value).lower(), str(e.value)
    assert str(path.parent) not in str(e.value)  # never a server path


def test_valid_pdf_passes(pdf):
    r = check_file(pdf)
    assert (r.kind, r.pages, r.warnings) == ("pdf", 2, [])


def test_password_pdf_refused(tmp_path, pdf):
    p = tmp_path / "locked.pdf"
    fitz.open(pdf).save(p, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
    refused(p, "password-protected")


@pytest.mark.parametrize("cut", [300, 40])
def test_truncated_pdf_refused(tmp_path, pdf, cut):
    refused(write(tmp_path, "cut.pdf", pdf.read_bytes()[:cut]), "Corrupted PDF")


def test_garbage_pdf_refused(tmp_path):
    refused(write(tmp_path, "g.pdf", b"%PDF-1.7\n garbage, not a pdf"), "Corrupted PDF")


def test_repairable_pdf_accepted_with_warning(tmp_path, pdf):
    data = pdf.read_bytes()
    r = check_file(write(tmp_path, "cut.pdf", data[: data.rfind(b"xref")]))
    assert r.pages == 2 and "repaired" in r.warnings[0]


def test_truncated_png_refused(tmp_path):
    buf = io.BytesIO()
    text_image().save(buf, "PNG")
    refused(write(tmp_path, "half.png", buf.getvalue()[: len(buf.getvalue()) // 2]), "Corrupted image")


def test_truncated_jpeg_refused(tmp_path):
    data = (DATASET / "photo_00.jpg").read_bytes()
    refused(write(tmp_path, "half.jpg", data[: len(data) // 3]), "Corrupted image")


def test_broken_xlsx_refused(tmp_path):
    refused(write(tmp_path, "b.xlsx", b"PK\x03\x04 not a zip"), "Corrupted XLSX")


def test_zip_that_is_not_a_workbook_refused(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<w:document/>")  # e.g. a .docx renamed .xlsx
    refused(write(tmp_path, "report.xlsx", buf.getvalue()), "is a Word document")


def test_xlsx_with_damaged_part_refused(tmp_path):
    import pandas as pd
    p = tmp_path / "ok.xlsx"
    pd.DataFrame({"invoice": ["A-1"] * 200, "total": range(200)}).to_excel(p, index=False)
    data = bytearray(p.read_bytes())
    i = data.index(b"xl/worksheets/sheet1.xml") + 200  # inside that part's compressed bytes
    data[i:i + 8] = b"\xff" * 8
    refused(write(tmp_path, "bad.xlsx", bytes(data)), "Corrupted XLSX")


def test_valid_xlsx_passes(tmp_path):
    import pandas as pd
    p = tmp_path / "ok.xlsx"
    with pd.ExcelWriter(p) as w:
        pd.DataFrame({"invoice": ["A-1"], "total": [10]}).to_excel(w, sheet_name="Invoices", index=False)
        pd.DataFrame({"x": [1]}).to_excel(w, sheet_name="Other", index=False)
    assert check_file(p).pages == 2


def test_binary_csv_refused(tmp_path):
    refused(write(tmp_path, "x.csv", b"invoice,total\x00\x01\x02\nA,1\n"), "binary data")


def test_header_only_csv_refused(tmp_path):
    refused(write(tmp_path, "x.csv", b"invoice,total\n"), "no data")


def test_valid_csv_passes(tmp_path):
    assert check_file(write(tmp_path, "x.csv", b"invoice,total\nA-1,10\n")).kind == "csv"


@pytest.mark.parametrize("name", ["corrupt_zip.xlsx", "corrupt_not_an_image.jpg"])
def test_dataset_corrupt_files_refused(name):
    with pytest.raises(ExtractionError):
        check_file(DATASET / name)


# ---------- upload image-quality check ----------

def test_blank_image_refused(tmp_path):
    p = tmp_path / "blank.png"
    Image.new("L", (1200, 1600), 255).save(p)
    refused(p, "blank")


def test_unusable_image_refused_with_reason(tmp_path):
    p = tmp_path / "smear.jpg"
    Image.fromarray(cv2.GaussianBlur(gray(DATASET / "photo_00.jpg"), (31, 31), 0)).save(p)
    refused(p, "too blurry")


def test_poor_image_accepted_with_warning():
    r = check_file(DATASET / "photo_04_poor.jpg")
    assert r.image_quality[0]["grade"] == "poor"
    assert r.warnings == ["Image is poor quality (blurry or out of focus): its invoices will need review"]


def test_good_image_no_warning():
    r = check_file(DATASET / "photo_00.jpg")
    assert r.warnings == [] and r.image_quality[0]["grade"] == "good"


def test_tiff_with_one_blank_page_accepted(tmp_path):
    p = tmp_path / "fax.tiff"
    text_image().save(p, save_all=True, append_images=[Image.new("L", (1240, 1754), 255)])
    r = check_file(p)
    assert r.pages == 2 and [q["grade"] for q in r.image_quality] == ["good", "blank"] and r.warnings == []


def test_tiff_with_only_blank_pages_refused(tmp_path):
    p = tmp_path / "fax.tiff"
    blank = Image.new("L", (1240, 1754), 255)
    blank.save(p, save_all=True, append_images=[blank])
    refused(p, "None of the 2 pages")


# ---------- worker: graded pages ----------

def test_blank_pdf_page_is_not_ocrd(tmp_path):
    doc = fitz.open()
    doc.new_page().insert_text((50, 60), "\n".join(LINES), fontsize=10)
    doc.new_page()  # blank separator page
    p = tmp_path / "two.pdf"
    doc.save(p)
    pages = list(extract(p))
    assert pages[0].method == "text" and pages[0].quality is None
    assert pages[1].method == "ocr" and pages[1].quality["grade"] == "blank" and pages[1].text == ""


def test_scanned_page_gets_a_grade(tmp_path):
    p = tmp_path / "scan.png"
    text_image().save(p)
    (page,) = list(extract(p))
    assert page.quality["grade"] == "good" and "INV-7781" in page.text


def _page(n, grade, conf=0.95):
    return DocumentPage(page_no=n, text="x " * 50, method="ocr", ocr_confidence=conf,
                        quality={"grade": grade, "problems": ["blurry or out of focus"] if grade != "good" else []})


def test_blank_pages_never_go_to_vision():
    pages = [_page(1, "blank", conf=None), _page(2, "poor", conf=0.4)]
    assert tasks._vision_pages(pages) == [2]


def test_invoice_on_poor_page_carries_the_problem(monkeypatch):
    pages = [_page(1, "good"), _page(2, "poor"), _page(3, "good")]
    monkeypatch.setattr(tasks, "extract_invoices", lambda tp: [
        {"invoice_number": "A", "page_start": 1, "page_end": 1, "line_items": []},
        {"invoice_number": "B", "page_start": 2, "page_end": 3, "line_items": []}])
    a, b = tasks._ai_extract(Document(stored_path="/x", file_type="pdf"), pages)
    assert "image_quality" not in a
    assert b["image_quality"] == [{"page": 2, "grade": "poor", "problems": ["blurry or out of focus"]}]


def test_image_quality_issue_sends_to_review():
    issues = validate_invoice({"invoice_number": "A", "invoice_date": "2024-03-15", "supplier_name": "S",
                               "total": 10.0, "line_items": [],
                               "image_quality": [{"page": 2, "grade": "poor", "problems": ["too dark"]}]})
    (iq,) = [i for i in issues if i["code"] == "IMAGE_QUALITY"]
    assert iq["severity"] == "error" and "Page 2" in iq["message"] and "too dark" in iq["message"]
    assert needs_review(issues)


def test_image_quality_flag_survives_a_correction(db_session):
    from app.tasks import save_invoices
    from app.validation.service import revalidate
    s = db_session
    d = Document(filename="p.jpg", stored_path="/x", file_type="image", size_bytes=1, sha256="q",
                 status="completed")
    s.add(d)
    s.flush()
    (inv,) = save_invoices(s, d, [{
        "invoice_number": "Q-1", "invoice_date": "2024-03-15", "supplier_name": "S", "total": 10.0,
        "confidence": {}, "line_items": [], "page_start": 1, "page_end": 1,
        "image_quality": [{"page": 1, "grade": "poor", "problems": ["too dark"]}]}])
    s.commit()
    inv.total = 11.0
    revalidate(s, inv)
    s.commit()
    s.refresh(inv)
    assert "IMAGE_QUALITY" in {i.code for i in inv.issues} and inv.needs_review
