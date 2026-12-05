"""PDF extraction: use the embedded text layer; fall back to OCR per page when it's a scan."""
from pathlib import Path
from typing import Iterator

import fitz  # PyMuPDF
from PIL import Image

from .ocr import ocr_image
from .router import ExtractedPage, ExtractionError

MIN_TEXT_CHARS = 40  # fewer real characters than this on a page = treat as scanned
OCR_DPI = 300


def extract_pdf(path: str | Path) -> Iterator[ExtractedPage]:
    try:
        doc = fitz.open(path)
    except Exception as e:  # PyMuPDF raises several types for broken files
        raise ExtractionError(f"Corrupted or unreadable PDF: {e}") from e
    if doc.needs_pass:
        raise ExtractionError("PDF is password-protected")
    if doc.page_count == 0:
        raise ExtractionError("PDF has no pages")

    with doc:
        for i in range(doc.page_count):
            try:
                page = doc.load_page(i)
                text = page.get_text("text", sort=True).strip()
                if len(text.replace(" ", "").replace("\n", "")) >= MIN_TEXT_CHARS:
                    yield ExtractedPage(page_no=i + 1, text=text, method="text")
                    continue
                pix = page.get_pixmap(dpi=OCR_DPI, colorspace=fitz.csGRAY)
                img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
                ocr_text, conf = ocr_image(img)
                yield ExtractedPage(page_no=i + 1, text=ocr_text, method="ocr", ocr_confidence=conf)
            except Exception as e:
                # one broken page must not kill a 1000-page document
                yield ExtractedPage(page_no=i + 1, text="", method="error",
                                    label=f"page error: {e}"[:250])
