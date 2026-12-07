"""Detects the real file type from its bytes and sends it to the right extractor."""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator


class ExtractionError(Exception):
    """File is corrupted, unsupported, or unreadable."""


@dataclass
class ExtractedPage:
    page_no: int
    text: str
    method: str  # "text" | "ocr" | "table"
    ocr_confidence: float | None = None
    label: str | None = None
    tables: list | None = field(default=None)
    quality: dict | None = None  # image-quality grade of a page image (see quality.py)


SUPPORTED = {"pdf", "image", "xlsx", "xls", "csv"}


def detect_type(path: str | Path) -> str:
    """Use magic bytes, not the file extension (extensions can lie)."""
    path = Path(path)
    with open(path, "rb") as f:
        head = f.read(8)
    if not head:
        raise ExtractionError("File is empty")
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith((b"\x89PNG", b"\xff\xd8\xff", b"II*\x00", b"MM\x00*")):
        return "image"
    if head.startswith(b"PK\x03\x04"):
        return "xlsx"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "xls"
    if path.suffix.lower() in {".csv", ".txt"}:
        return "csv"
    raise ExtractionError(f"Unsupported or unrecognised file type: {path.name}")


def extract(path: str | Path) -> Iterator[ExtractedPage]:
    """Yield pages one at a time so 1000-page PDFs never sit fully in memory."""
    kind = detect_type(path)
    if kind == "pdf":
        from .pdf import extract_pdf
        yield from extract_pdf(path)
    elif kind == "image":
        from .ocr import extract_image
        yield from extract_image(path)
    else:
        from .sheets import extract_sheet
        yield from extract_sheet(path, kind)
