"""Guardrail for unsupported files: refused by name, or by content whatever the name says."""
import io
import json
import zipfile
from pathlib import Path

import fitz
import pytest
from PIL import Image

from app.extraction import ExtractionError
from app.extraction.filetypes import extension_message, sniff_unsupported
from app.extraction.integrity import check_file

DATASET = Path(__file__).resolve().parents[1] / "eval" / "dataset"
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 504


def write(tmp_path, name, data: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(data)
    return p


def zipped(*entries: tuple[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, content in entries:
            z.writestr(name, content)
    return buf.getvalue()


def image_bytes(fmt: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(buf, fmt)
    return buf.getvalue()


def refused(path: Path, *words: str) -> str:
    with pytest.raises(ExtractionError) as e:
        check_file(path)
    msg = str(e.value)
    for w in words:
        assert w.lower() in msg.lower(), msg
    assert str(path.parent) not in msg  # never a server path
    return msg


# ---------- refused by content, whatever the name ----------

@pytest.mark.parametrize("name,data,words", [
    ("invoice.pdf", b"MZ\x90\x00" + b"\x00" * 200, ["Windows program", "never accepted"]),
    ("ledger.csv", b"\x7fELF\x02\x01\x01" + b"\x00" * 200, ["Linux program"]),
    ("ledger.csv", b"#!/bin/sh\nrm -rf /\n", ["script"]),
    ("ledger.csv", b"<!DOCTYPE html><html><body>Invoice</body></html>", ["web page", "PDF"]),
    ("ledger.csv", b"\xef\xbb\xbf\n\n  <html><script>alert(1)</script></html>", ["web page"]),
    ("scan.png", b'<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg"/>', ["SVG"]),
    ("data.csv", b'<?xml version="1.0"?><Invoice/>', ["XML"]),
    ("ledger.csv", b"{\\rtf1\\ansi Invoice}", ["RTF", "PDF"]),
    ("ledger.csv", b"From: billing@example.com\nSubject: Invoice 42\n\nSee attached", ["email", "attached"]),
    ("photo.jpg", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 100, ["HEIC", "JPEG"]),
    ("photo.jpg", b"\x00\x00\x00\x1cftypavif" + b"\x00" * 100, ["AVIF"]),
    ("photo.jpg", b"\x00\x00\x00\x18ftypisom" + b"\x00" * 100, ["video"]),
    ("invoices.csv", b"\x1f\x8b\x08\x00" + b"\x00" * 50, ["archive", "Unpack"]),
    ("invoices.csv", b"Rar!\x1a\x07\x00" + b"\x00" * 50, ["archive"]),
])
def test_disguised_files_refused(tmp_path, name, data, words):
    refused(write(tmp_path, name, data), *words)


@pytest.mark.parametrize("fmt,name,words", [
    ("GIF", "scan.png", ["GIF image", "JPEG or PNG"]),
    ("BMP", "scan.jpg", ["BMP image"]),
    ("WEBP", "scan.jpg", ["WebP image"]),
])
def test_unsupported_image_formats_refused(tmp_path, fmt, name, words):
    refused(write(tmp_path, name, image_bytes(fmt)), *words)


@pytest.mark.parametrize("entries,words", [
    ([("word/document.xml", "<w:document/>")], ["Word document", "PDF"]),
    ([("ppt/presentation.xml", "<p/>")], ["PowerPoint"]),
    ([("mimetype", "application/vnd.oasis.opendocument.spreadsheet")], ["OpenDocument spreadsheet", ".xlsx"]),
    ([("xl/workbook.bin", "")], ["binary Excel"]),
    ([("a.pdf", "%PDF"), ("b.pdf", "%PDF")], ["ZIP archive", "Unpack"]),
])
def test_zip_based_lookalikes_refused(tmp_path, entries, words):
    refused(write(tmp_path, "ledger.xlsx", zipped(*entries)), *words)


def test_workbook_with_macros_refused(tmp_path):
    import pandas as pd
    p = tmp_path / "ok.xlsx"
    pd.DataFrame({"invoice": ["A-1"], "total": [10]}).to_excel(p, index=False)
    with zipfile.ZipFile(p, "a") as z:  # what an .xlsm renamed .xlsx carries
        z.writestr("xl/vbaProject.bin", b"\x00macro")
    refused(p, "macros", "without macros")


@pytest.mark.parametrize("stream,words", [
    ("EncryptedPackage", ["password-protected", "Remove the password"]),
    ("WordDocument", ["Word document"]),
    ("PowerPoint Document", ["PowerPoint"]),
    ("__substg1.0_0037001F", ["Outlook email"]),
    ("_VBA_PROJECT", ["macros"]),
])
def test_ole_lookalikes_refused(tmp_path, stream, words):
    """.doc, .ppt, .msg and password-protected .xlsx share the .xls container format: before,
    all of them were reported as "Corrupted XLS"."""
    data = OLE + stream.encode("utf-16-le") + b"\x00" * 64
    refused(write(tmp_path, "ledger.xls", data), *words)


def test_ole_workbook_left_to_excel_reader(tmp_path):
    assert sniff_unsupported(write(tmp_path, "ledger.xls", OLE + "Workbook".encode("utf-16-le"))) is None


# ---------- content that matches nothing ----------

def test_text_named_pdf_says_content_does_not_match(tmp_path):
    refused(write(tmp_path, "invoice.pdf", b"this is not a pdf at all"), "not a PDF", "ends in .pdf")


def test_random_bytes_named_png(tmp_path):
    refused(write(tmp_path, "scan.png", bytes(range(256)) * 4), "not an image", ".png")


# ---------- accepted, with a warning when name and content disagree ----------

def test_pdf_named_png_accepted_with_warning(tmp_path):
    doc = fitz.open()
    doc.new_page().insert_text((50, 60), "INVOICE #1", fontsize=12)
    p = tmp_path / "scan.png"
    doc.save(p)
    r = check_file(p)
    assert r.kind == "pdf"
    assert r.warnings == ["The name ends in .png but the file is a PDF: it was processed as a PDF"]


def test_csv_with_from_header_is_not_an_email(tmp_path):
    r = check_file(write(tmp_path, "x.csv", b"From,To,Amount\nAcme,Globex,10\n"))
    assert r.kind == "csv" and r.warnings == []


def test_every_valid_dataset_file_passes():
    """Regression: the guardrail must not refuse any document the evaluation expects to process."""
    labels = json.loads((DATASET / "labels.json").read_text())
    docs = labels["documents"] if isinstance(labels, dict) else labels
    valid = [d["file"] for d in docs if d.get("expect") != "reject"]
    assert len(valid) >= 40
    for f in valid:
        assert sniff_unsupported(DATASET / f) is None, f
        assert not any("name ends in" in w for w in check_file(DATASET / f).warnings), f


# ---------- refused by name ----------

@pytest.mark.parametrize("name,expected", [
    ("IMG_0042.HEIC", ".heic files (an iPhone HEIC photo) aren't supported. Export it as JPEG"),
    ("invoice.docx", ".docx files (a Word document) aren't supported. Save or print it as PDF"),
    ("invoices.zip", ".zip files (a ZIP archive) aren't supported. Unpack it"),
    ("setup.exe", ".exe files (a program) aren't supported. Programs and scripts are never accepted."),
    ("notes.abc", ".abc files aren't supported. Upload PDF, JPG, PNG, TIFF, XLSX, XLS or CSV files."),
    ("README", "The file has no extension"),
])
def test_extension_messages(name, expected):
    assert extension_message(name).startswith(expected)
