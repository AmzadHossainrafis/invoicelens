"""Render one page of a PDF or image file to PNG/JPEG bytes (UI previews and Gemini vision)."""
import io
from pathlib import Path

import fitz
from PIL import Image, ImageSequence


class PageOutOfRange(ValueError):
    pass


def render_page(path: str | Path, file_type: str, page_no: int, width: int, fmt: str = "PNG") -> bytes:
    if file_type == "pdf":
        with fitz.open(path) as pdf:
            if not 1 <= page_no <= pdf.page_count:
                raise PageOutOfRange(page_no)
            page = pdf.load_page(page_no - 1)
            zoom = width / page.rect.width
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    else:
        with Image.open(path) as src:
            frames = ImageSequence.Iterator(src)
            for i, frame in enumerate(frames, start=1):
                if i == page_no:
                    img = frame.convert("RGB")
                    break
            else:
                raise PageOutOfRange(page_no)
        if img.width > width:
            img = img.resize((width, round(img.height * width / img.width)))
    buf = io.BytesIO()
    if fmt == "JPEG":
        img.save(buf, "JPEG", quality=88)
    else:
        img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
