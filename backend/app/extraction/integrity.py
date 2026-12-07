"""Upload guardrail: open and verify a file before it is stored and queued.

A file that can't be processed is refused at upload with the reason, instead of being queued,
costing a worker run (and possibly Gemini calls) and only then failing. check_file raises
ExtractionError for a file to refuse; otherwise it returns what was found, with warnings for
problems that don't stop processing (a repaired PDF, a poor photo).
"""
import warnings
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageSequence, UnidentifiedImageError

from . import filetypes, quality
from .router import ExtractionError, detect_type

MAX_FRAMES_CHECKED = 50  # quality of a long fax TIFF: the first 50 pages are enough to judge it
SNIFF_BYTES = 64 * 1024


@dataclass
class FileCheck:
    kind: str
    warnings: list[str] = field(default_factory=list)
    pages: int | None = None
    image_quality: list[dict] = field(default_factory=list)  # per checked frame, for images


def check_file(path: str | Path) -> FileCheck:
    path = Path(path)
    if refusal := filetypes.sniff_unsupported(path):  # e.g. HTML named .csv, HEIC named .jpg
        raise ExtractionError(refusal)
    try:
        kind = detect_type(path)  # empty files are refused here
    except ExtractionError as e:
        if "unrecognised" not in str(e):
            raise
        raise ExtractionError(filetypes.unrecognised_message(path)) from e
    result = FileCheck(kind)
    if warning := filetypes.mismatch_warning(path, kind):
        result.warnings.append(warning)
    {"pdf": _check_pdf, "image": _check_image, "xlsx": _check_xlsx,
     "xls": _check_xls, "csv": _check_csv}[kind](path, result)
    return result


def _check_pdf(path: Path, r: FileCheck) -> None:
    import fitz
    try:
        doc = fitz.open(path)
    except Exception as e:  # noqa: BLE001  PyMuPDF raises several types for broken files
        raise ExtractionError("Corrupted PDF: the file can't be opened") from e
    with doc:
        if doc.needs_pass:
            raise ExtractionError("PDF is password-protected: remove the password and upload it again")
        if doc.page_count == 0:
            raise ExtractionError("Corrupted PDF: no readable pages")
        try:  # a broken page tree often only shows when a page is loaded
            for i in {0, doc.page_count - 1}:
                doc.load_page(i).get_text("words")
        except Exception as e:  # noqa: BLE001
            raise ExtractionError("Corrupted PDF: its pages can't be read") from e
        r.pages = doc.page_count
        if doc.is_repaired:
            r.warnings.append("The file is damaged and had to be repaired: some content may be missing, "
                              "so its invoices will need review")


def _check_image(path: Path, r: FileCheck) -> None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as img:
                img.verify()  # structure and checksums; the image can't be used afterwards
            frames = []
            with Image.open(path) as img:
                for i, frame in enumerate(ImageSequence.Iterator(img)):
                    frame.load()  # decodes the pixels: catches truncated files
                    if i < MAX_FRAMES_CHECKED:
                        frames.append(quality.assess(frame))
                r.pages = i + 1
    except (Image.DecompressionBombWarning, Image.DecompressionBombError) as e:
        raise ExtractionError("Image is too large (too many pixels) to process") from e
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as e:
        raise ExtractionError("Corrupted image: the file is incomplete or damaged") from e

    r.image_quality = [{"page": n, **q.to_dict()} for n, q in enumerate(frames, 1)]
    readable = [q for q in frames if q.grade in ("good", "poor")]
    if not readable:
        first = frames[0]
        what = "is blank" if first.grade == "blank" else f"can't be read: {first.summary}"
        where = "The image" if r.pages == 1 else f"None of the {len(frames)} pages checked is readable; page 1"
        raise ExtractionError(f"{where} {what}. Take a new photo or scan and upload it again")
    for n, q in enumerate(frames, 1):
        if q.grade == "blank":
            continue
        where = "Image" if r.pages == 1 else f"Page {n}"
        if q.grade == "unusable":
            r.warnings.append(f"{where} looks unreadable ({q.summary}): anything found on it will need review")
        elif q.grade == "poor":
            r.warnings.append(f"{where} is poor quality ({q.summary}): its invoices will need review")


def _check_xlsx(path: Path, r: FileCheck) -> None:
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "xl/workbook.xml" not in names:
                raise ExtractionError("Not an Excel workbook: the file is a ZIP archive of another kind")
            if (bad := z.testzip()) is not None:  # CRC check of every part
                raise ExtractionError(f"Corrupted XLSX: part '{bad}' is damaged")
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError) as e:  # zlib.error: a damaged part
        raise ExtractionError("Corrupted XLSX: the file is incomplete or damaged") from e
    try:
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True)
        r.pages = len(wb.sheetnames)
        wb.close()
    except Exception as e:  # noqa: BLE001
        raise ExtractionError("Corrupted XLSX: the workbook can't be opened") from e
    if not r.pages:
        raise ExtractionError("Workbook has no sheets")


def _check_xls(path: Path, r: FileCheck) -> None:
    try:
        import xlrd
        book = xlrd.open_workbook(path, on_demand=True)
        r.pages = book.nsheets
        book.release_resources()
    except Exception as e:  # noqa: BLE001
        raise ExtractionError("Corrupted XLS: the workbook can't be opened") from e
    if not r.pages:
        raise ExtractionError("Workbook has no sheets")


def _check_csv(path: Path, r: FileCheck) -> None:
    with open(path, "rb") as f:
        head = f.read(SNIFF_BYTES)
    if b"\x00" in head:
        raise ExtractionError("Not a text CSV: the file contains binary data")
    from .sheets import _read_csv
    df = _read_csv(path)  # raises ExtractionError for malformed or undecodable files
    if df.dropna(how="all").empty:
        raise ExtractionError("CSV has no data rows")
    r.pages = 1
