"""Image-quality guardrail: is a page image good enough to read?

Every page image (a photo, a TIFF frame, a scanned PDF page) is graded with OpenCV:

  good      read normally
  poor      read, but the invoices on it are sent to review (IMAGE_QUALITY)
  unusable  nobody could read it: an uploaded image is refused; a PDF page is skipped
  blank     no writing on it (e.g. a separator page): skipped, never flagged

Measurements are taken after scaling the image to MEASURE_SIDE px on its long side, so they
don't depend on the camera's resolution. Thresholds were set from the evaluation dataset
(backend/eval/dataset) and deliberately damaged copies of it:

  measure                 good scans/photos   the 2 "poor" photos   damaged copies
  sharpness (Laplacian)   94 .. 1256          12 .. 14              blur 15px: 5, 31px: 1
  edge strength (p99.5)   327 .. 668          246 .. 251            washed out: 24..68, blank: 0
  brightness (mean)       163 .. 255          163                   very dark: 22
  megapixels              0.49 .. 8.7         0.35                  200 px wide: 0.05

The spread of grey values (std) is NOT used for contrast: a clean, sparse page (packing list,
std 9) scores like a washed-out one. Edge strength, the strongest 0.5% of gradients, tells
"faint writing" from "little writing".
"""
from dataclasses import asdict, dataclass, field

import cv2
import numpy as np
from PIL import Image

MEASURE_SIDE = 1000

BLANK_EDGES = 15          # strongest edges this weak: nothing written on the page
UNUSABLE_EDGES = 40       # writing so faint it can't be told from paper
POOR_EDGES = 180
UNUSABLE_DARK = 25        # mean grey level
POOR_DARK = 80
UNUSABLE_SHARPNESS = 3    # ...and edges below BLUR_EDGES: a smear, not text
BLUR_EDGES = 160
POOR_SHARPNESS = 50
UNUSABLE_MEGAPIXELS = 0.06
POOR_MEGAPIXELS = 0.25

GRADES = ("good", "poor", "unusable")  # in order of severity; "blank" stands apart


@dataclass
class Quality:
    grade: str  # good | poor | unusable | blank
    problems: list[str] = field(default_factory=list)  # plain-language reasons
    metrics: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def summary(self) -> str:
        return "; ".join(self.problems)


def _gray(img) -> np.ndarray:
    if isinstance(img, Image.Image):
        return np.asarray(img.convert("L"))
    arr = np.asarray(img)
    return cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY) if arr.ndim == 3 else arr


def measure(img) -> dict:
    gray = _gray(img)
    h, w = gray.shape[:2]
    scale = MEASURE_SIDE / max(h, w)
    g = cv2.resize(gray, None, fx=scale, fy=scale,
                   interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    gx, gy = cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1)
    return {
        "width": int(w), "height": int(h), "megapixels": round(w * h / 1e6, 2),
        "brightness": round(float(gray.mean()), 1),
        "sharpness": round(float(cv2.Laplacian(g, cv2.CV_64F).var()), 1),
        "edge_strength": round(float(np.percentile(cv2.magnitude(gx, gy), 99.5)), 1),
    }


def assess(img) -> Quality:
    """Grade one page image (PIL image or numpy array)."""
    m = measure(img)
    if m["edge_strength"] < BLANK_EDGES:
        return Quality("blank", ["the page is blank: no writing is visible"], m)

    unusable, poor = [], []
    if m["megapixels"] < UNUSABLE_MEGAPIXELS:
        unusable.append(f"far too small to read ({m['width']}×{m['height']} px)")
    elif m["megapixels"] < POOR_MEGAPIXELS:
        poor.append(f"low resolution ({m['width']}×{m['height']} px)")
    if m["brightness"] < UNUSABLE_DARK:
        unusable.append("far too dark to read")
    elif m["brightness"] < POOR_DARK:
        poor.append("too dark")
    if m["edge_strength"] < UNUSABLE_EDGES:
        unusable.append("so faint or washed out that the writing can't be seen")
    elif m["edge_strength"] < POOR_EDGES:
        poor.append("low contrast (faint or washed out)")
    if m["sharpness"] < UNUSABLE_SHARPNESS and m["edge_strength"] < BLUR_EDGES:
        unusable.append("too blurry to read")
    elif m["sharpness"] < POOR_SHARPNESS:
        poor.append("blurry or out of focus")

    if unusable:
        return Quality("unusable", unusable + poor, m)
    return Quality("poor" if poor else "good", poor, m)
