"""PDF extraction: use the embedded text layer; fall back to OCR per page when it's a scan."""
from pathlib import Path
from typing import Iterator

import fitz  # PyMuPDF
from PIL import Image

from .ocr import ocr_image
from .quality import assess
from .router import ExtractedPage, ExtractionError

MIN_TEXT_CHARS = 40  # fewer real characters than this on a page = treat as scanned
OCR_DPI = 300


def layout_text(page) -> str:
    """Rebuild reading order from word boxes: rows by vertical centre, left to right, wide gaps
    kept as column breaks. (get_text(sort=True) merged a right-column line into a slightly lower
    left-column line, out of order and without a space: "2024-70163VAT Reg: ...".)"""
    words = sorted(page.get_text("words"), key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    rows: list[dict] = []
    for w in words:
        cy, h = (w[1] + w[3]) / 2, w[3] - w[1]
        r = rows[-1] if rows else None
        if r and abs(cy - r["cy"]) <= max(2.0, 0.5 * min(h, r["h"])):
            r["words"].append(w)
            r["cy"] += (cy - r["cy"]) / len(r["words"])  # running mean, so rows don't drift
        else:
            rows.append({"cy": cy, "h": h, "words": [w]})
    lines = []
    for r in rows:
        ws = sorted(r["words"], key=lambda w: w[0])
        parts = [ws[0][4]]
        for prev, w in zip(ws, ws[1:]):
            char_w = (prev[2] - prev[0]) / max(1, len(prev[4]))
            parts.append("    " if w[0] - prev[2] > 3 * char_w else " ")
            parts.append(w[4])
        lines.append("".join(parts))
    return "\n".join(lines).strip()


def extract_pdf(path: str | Path) -> Iterator[ExtractedPage]:
    try:
        doc = fitz.open(path)
    except Exception as e:  # PyMuPDF raises several types for broken files
        raise ExtractionError(f"Corrupted or unreadable PDF: {e}") from e
    if doc.needs_pass:
        raise ExtractionError("PDF is password-protected")
    if doc.page_count == 0:
        raise ExtractionError("PDF has no pages")

    repaired = doc.is_repaired  # MuPDF had to rebuild a damaged/truncated file
    with doc:
        for i in range(doc.page_count):
            try:
                page = doc.load_page(i)
                text = layout_text(page)
                label = "REPAIRED" if repaired else None
                if len(text.replace(" ", "").replace("\n", "")) >= MIN_TEXT_CHARS:
                    yield ExtractedPage(page_no=i + 1, text=text, method="text", label=label)
                    continue
                pix = page.get_pixmap(dpi=OCR_DPI, colorspace=fitz.csGRAY)
                img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
                q = assess(img)
                if q.grade == "blank":  # e.g. a separator page: nothing to OCR or send to Gemini
                    yield ExtractedPage(page_no=i + 1, text="", method="ocr", ocr_confidence=None,
                                        label=label, quality=q.to_dict())
                    continue
                ocr_text, conf = ocr_image(img)
                yield ExtractedPage(page_no=i + 1, text=ocr_text, method="ocr", ocr_confidence=conf,
                                    label=label, quality=q.to_dict())
            except Exception as e:
                # one broken page must not kill a 1000-page document
                yield ExtractedPage(page_no=i + 1, text="", method="error",
                                    label=f"page error: {e}"[:250])
