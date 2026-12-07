"""OCR with preprocessing for poor-quality scans."""
from pathlib import Path
from typing import Iterator

import cv2
import numpy as np
import pytesseract
from PIL import Image, ImageSequence, UnidentifiedImageError

from .quality import assess
from .router import ExtractedPage, ExtractionError

MIN_WIDTH = 1600  # upscale small images: Tesseract is much better at ~300 DPI


def preprocess(img: Image.Image) -> np.ndarray:
    """Grayscale -> upscale -> denoise -> deskew -> adaptive threshold."""
    arr = np.array(img.convert("L"))
    h, w = arr.shape
    if w < MIN_WIDTH:
        scale = MIN_WIDTH / w
        arr = cv2.resize(arr, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    arr = cv2.fastNlMeansDenoising(arr, h=10)
    arr = _deskew(arr)
    return cv2.adaptiveThreshold(arr, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                 cv2.THRESH_BINARY, 31, 15)


def _deskew(gray: np.ndarray) -> np.ndarray:
    coords = np.column_stack(np.where(gray < 128))
    if len(coords) < 100:
        return gray
    angle = cv2.minAreaRect(coords.astype(np.float32))[-1]
    angle = -(90 + angle) if angle < -45 else -angle
    if angle > 45:
        angle -= 90
    if abs(angle) < 0.5 or abs(angle) > 15:
        return gray
    h, w = gray.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    return cv2.warpAffine(gray, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def ocr_image(img: Image.Image) -> tuple[str, float]:
    """Return (text, mean word confidence 0..1)."""
    processed = preprocess(img)
    data = pytesseract.image_to_data(processed, config="--oem 1 --psm 6",
                                     output_type=pytesseract.Output.DICT)
    confs = [float(c) for c, t in zip(data["conf"], data["text"]) if t.strip() and float(c) >= 0]
    text = pytesseract.image_to_string(processed, config="--oem 1 --psm 6")
    conf = round(sum(confs) / len(confs) / 100, 3) if confs else 0.0
    return text.strip(), conf


def extract_image(path: str | Path) -> Iterator[ExtractedPage]:
    """PNG/JPG = 1 page, multi-frame TIFF = many pages."""
    try:
        img = Image.open(path)
        img.load()
    except (UnidentifiedImageError, OSError) as e:
        raise ExtractionError(f"Corrupted or unreadable image: {e}") from e
    for i, frame in enumerate(ImageSequence.Iterator(img), start=1):
        frame = frame.copy()
        q = assess(frame)
        if q.grade == "blank":
            yield ExtractedPage(page_no=i, text="", method="ocr", ocr_confidence=None, quality=q.to_dict())
            continue
        text, conf = ocr_image(frame)
        yield ExtractedPage(page_no=i, text=text, method="ocr", ocr_confidence=conf, quality=q.to_dict())
