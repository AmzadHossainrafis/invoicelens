"""Extraction tests. Fixtures are generated on the fly, so no binary files live in the repo."""
import fitz
import pandas as pd
import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from app.extraction import ExtractionError, detect_type, extract

INVOICE_TEXT = "INVOICE INV-1001\nSupplier: Acme Supplies Ltd\nTotal: 1,250.00 USD"


def _font(size=36):
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default(size)


def _text_image(text=INVOICE_TEXT, blur=0.0) -> Image.Image:
    img = Image.new("RGB", (1400, 400), "white")
    ImageDraw.Draw(img).multiline_text((40, 40), text, fill="black", font=_font(), spacing=20)
    return img.filter(ImageFilter.GaussianBlur(blur)) if blur else img


@pytest.fixture
def digital_pdf(tmp_path):
    p = tmp_path / "digital.pdf"
    doc = fitz.open()
    for i in range(3):
        doc.new_page().insert_text((72, 72), f"{INVOICE_TEXT}\nPage {i + 1}", fontsize=12)
    doc.save(p)
    return p


@pytest.fixture
def scanned_pdf(tmp_path):
    img_path = tmp_path / "scan.png"
    _text_image().save(img_path)
    p = tmp_path / "scanned.pdf"
    doc = fitz.open()
    page = doc.new_page(width=700, height=200)
    page.insert_image(page.rect, filename=str(img_path))
    doc.save(p)
    return p


def test_detect_type_uses_magic_bytes_not_extension(tmp_path, digital_pdf):
    fake = tmp_path / "invoice.png"
    fake.write_bytes(digital_pdf.read_bytes())
    assert detect_type(fake) == "pdf"


def test_digital_pdf_uses_text_layer_and_keeps_all_pages(digital_pdf):
    pages = list(extract(digital_pdf))
    assert [p.page_no for p in pages] == [1, 2, 3]
    assert all(p.method == "text" for p in pages)
    assert "INV-1001" in pages[0].text


def test_scanned_pdf_falls_back_to_ocr(scanned_pdf):
    (page,) = list(extract(scanned_pdf))
    assert page.method == "ocr"
    assert "INV-1001" in page.text
    assert page.ocr_confidence > 0.5


@pytest.mark.parametrize("fmt,ext", [("PNG", "png"), ("JPEG", "jpg"), ("TIFF", "tiff")])
def test_image_ocr(tmp_path, fmt, ext):
    p = tmp_path / f"inv.{ext}"
    _text_image().save(p, fmt)
    (page,) = list(extract(p))
    assert "INV-1001" in page.text
    assert "Acme" in page.text


def test_low_quality_image_still_readable(tmp_path):
    p = tmp_path / "blurry.jpg"
    small = _text_image(blur=1.2).resize((700, 200))
    small.save(p, "JPEG", quality=30)
    (page,) = list(extract(p))
    assert "INV-1001" in page.text


def test_multipage_tiff(tmp_path):
    p = tmp_path / "multi.tiff"
    frames = [_text_image(f"INVOICE INV-200{i}") for i in range(2)]
    frames[0].save(p, save_all=True, append_images=frames[1:])
    pages = list(extract(p))
    assert len(pages) == 2
    assert "INV-2001" in pages[1].text


def test_xlsx_multiple_sheets(tmp_path):
    p = tmp_path / "book.xlsx"
    with pd.ExcelWriter(p) as w:
        pd.DataFrame({"invoice_number": ["INV-1", "INV-2"], "total": [10.5, 20]}).to_excel(
            w, sheet_name="Invoices", index=False)
        pd.DataFrame({"sku": ["A"], "qty": [3]}).to_excel(w, sheet_name="Items", index=False)
    pages = list(extract(p))
    assert [p.label for p in pages] == ["Invoices", "Items"]
    assert pages[0].tables[0]["rows"][1] == {"invoice_number": "INV-2", "total": 20.0}


def test_csv_semicolon_and_latin1(tmp_path):
    p = tmp_path / "data.csv"
    p.write_bytes("supplier;total\nCafé Ltd;99.5\n".encode("latin-1"))
    (page,) = list(extract(p))
    assert page.tables[0]["rows"][0] == {"supplier": "Café Ltd", "total": 99.5}
    assert page.label is None  # the stored file name must never be exposed


@pytest.mark.parametrize("name,content", [
    ("broken.pdf", b"%PDF-1.7\n garbage not a pdf"),
    ("empty.pdf", b""),
    ("broken.png", b"\x89PNG\r\n\x1a\n truncated"),
    ("broken.xlsx", b"PK\x03\x04 not a zip"),
    ("unknown.bin", b"\x00\x01\x02\x03 random"),
])
def test_corrupted_files_raise_clean_error(tmp_path, name, content):
    p = tmp_path / name
    p.write_bytes(content)
    with pytest.raises(ExtractionError):
        list(extract(p))


def test_damaged_pdf_is_repaired_and_marked(tmp_path, digital_pdf):
    """A download cut off before the cross-reference table: MuPDF rebuilds it, we flag it."""
    data = digital_pdf.read_bytes()
    p = tmp_path / "cut.pdf"
    p.write_bytes(data[: data.rfind(b"xref")])
    pages = list(extract(p))
    assert len(pages) == 3 and all(pg.label == "REPAIRED" for pg in pages)
    assert "INV-1001" in pages[0].text  # content still recovered


def test_intact_pdf_not_marked(digital_pdf):
    assert all(pg.label is None for pg in extract(digital_pdf))


def test_two_column_header_keeps_words_apart(tmp_path):
    """Regression: a right-column line slightly above a left-column line was glued onto it
    ("2024-70163VAT Reg: ..."), and the model returned that as the invoice number."""
    p = tmp_path / "cols.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((40, 90), "VAT Reg: 272717830", fontsize=8.5)
    page.insert_text((420, 85), "Invoice #", fontsize=10)
    page.insert_text((507, 85), "2024-70163", fontsize=10)
    page.insert_text((40, 140), "Widget   2 x 50.00   100.00 " * 2, fontsize=10)
    doc.save(p)
    (pg,) = list(extract(p))
    assert "2024-70163VAT" not in pg.text
    line = next(ln for ln in pg.text.splitlines() if "2024-70163" in ln)
    assert line.index("VAT Reg") < line.index("Invoice #") < line.index("2024-70163")
