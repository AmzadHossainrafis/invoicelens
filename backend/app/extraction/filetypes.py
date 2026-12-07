"""Upload guardrail for unsupported files: recognise what a file really is, and say what to do.

Two layers, both before anything is stored:
- by name: only SUPPORTED_EXT may be uploaded; other extensions get a reason and a fix
  ("save it as PDF", "export it as JPEG")
- by content: a file under an allowed name is checked for formats it must not be, whatever
  it is called: programs, scripts, web pages, Word/PowerPoint files, archives, HEIC photos,
  macro-enabled or password-protected workbooks. A text file with a .csv name is otherwise
  parsed as CSV, so an HTML page or a shell script named .csv must be caught here.

Messages never contain the stored file name; only the extension the uploader chose.
"""
import re
import zipfile
from pathlib import Path

SUPPORTED_EXT = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".xlsx", ".xls", ".csv"}
SUPPORTED_LIST = "PDF, JPG, PNG, TIFF, XLSX, XLS or CSV"
HEAD_BYTES = 4096

AS_PDF = "Save or print it as PDF and upload the PDF."
AS_IMAGE = "Save or export it as JPEG or PNG and upload that."
AS_SHEET = "Save it as .xlsx or .csv and upload that."
UNPACK = "Unpack it and upload the invoices inside."
ATTACHMENT = "Save the invoice attached to the email and upload that file."
NEVER = "Programs and scripts are never accepted."
HEIC = ("Export it as JPEG (on an iPhone: share it, or set Settings › Camera › Formats "
        "to Most Compatible) and upload that.")

# extension -> (what it is, what to do); for files refused by name
EXT_HINTS = {
    ".heic": ("an iPhone HEIC photo", HEIC), ".heif": ("a HEIF photo", HEIC),
    ".avif": ("an AVIF image", AS_IMAGE), ".webp": ("a WebP image", AS_IMAGE),
    ".gif": ("a GIF image", AS_IMAGE), ".bmp": ("a BMP image", AS_IMAGE),
    ".svg": ("an SVG drawing", AS_PDF), ".jp2": ("a JPEG 2000 image", AS_IMAGE),
    ".doc": ("a Word document", AS_PDF), ".docx": ("a Word document", AS_PDF),
    ".odt": ("an OpenDocument text", AS_PDF), ".rtf": ("an RTF document", AS_PDF),
    ".pages": ("a Pages document", AS_PDF), ".txt": ("a text file", AS_PDF),
    ".html": ("a web page", AS_PDF), ".htm": ("a web page", AS_PDF),
    ".ppt": ("a PowerPoint file", AS_PDF), ".pptx": ("a PowerPoint file", AS_PDF),
    ".xlsm": ("a macro-enabled workbook", "Save it as .xlsx without macros and upload that."),
    ".xlsb": ("a binary Excel workbook", AS_SHEET), ".ods": ("an OpenDocument spreadsheet", AS_SHEET),
    ".numbers": ("a Numbers spreadsheet", AS_SHEET), ".json": ("a JSON file", AS_SHEET),
    ".xml": ("an XML file", AS_PDF),
    ".zip": ("a ZIP archive", UNPACK), ".rar": ("a RAR archive", UNPACK),
    ".7z": ("a 7-Zip archive", UNPACK), ".gz": ("a compressed file", UNPACK),
    ".eml": ("an email", ATTACHMENT), ".msg": ("an Outlook email", ATTACHMENT),
    ".exe": ("a program", NEVER), ".dll": ("a program", NEVER), ".bat": ("a script", NEVER),
    ".cmd": ("a script", NEVER), ".ps1": ("a script", NEVER), ".sh": ("a script", NEVER),
    ".js": ("a script", NEVER), ".vbs": ("a script", NEVER), ".jar": ("a Java program", NEVER),
    ".apk": ("an Android app", NEVER), ".msi": ("an installer", NEVER), ".dmg": ("a disk image", NEVER),
}

# what each supported extension promises, for mismatch warnings
EXT_KIND = {".pdf": "pdf", ".jpg": "image", ".jpeg": "image", ".png": "image", ".tif": "image",
            ".tiff": "image", ".xlsx": "xlsx", ".xls": "xls", ".csv": "csv"}
KIND_NAME = {"pdf": "a PDF", "image": "an image", "xlsx": "an Excel workbook (.xlsx)",
             "xls": "an Excel 97–2003 workbook (.xls)", "csv": "a CSV file"}


def extension_message(filename: str) -> str:
    """Why a file is refused by its name."""
    ext = Path(filename).suffix.lower()
    if not ext:
        return f"The file has no extension, so its type is unknown. Upload {SUPPORTED_LIST} files."
    if ext in EXT_HINTS:
        what, advice = EXT_HINTS[ext]
        return f"{ext} files ({what}) aren't supported. {advice}"
    return f"{ext} files aren't supported. Upload {SUPPORTED_LIST} files."


def _refuse(what: str, advice: str) -> str:
    return f"This file is {what}, which isn't supported. {advice}"


def _utf16(name: str) -> bytes:
    return name.encode("utf-16-le")


def _sniff_ole(path: Path) -> str | None:
    """OLE2 container (.xls, but also .doc, .ppt, .msg and password-protected .xlsx): stream
    names in its directory say which. Only a positive match refuses; anything else is left
    for the Excel reader."""
    data = path.read_bytes()
    if _utf16("EncryptedPackage") in data or _utf16("EncryptionInfo") in data:
        return _refuse("a password-protected Office file",
                       "Remove the password in Excel (File › Info › Protect Workbook) and upload it again.")
    if _utf16("WordDocument") in data:
        return _refuse("a Word document", AS_PDF)
    if _utf16("PowerPoint Document") in data:
        return _refuse("a PowerPoint file", AS_PDF)
    if _utf16("__substg1.0_") in data:
        return _refuse("an Outlook email", ATTACHMENT)
    if _utf16("_VBA_PROJECT") in data:
        return _refuse("an Excel workbook with macros",
                       "Save it as .xlsx without macros and upload that.")
    return None


def _sniff_zip(path: Path) -> str | None:
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            mimetype = z.read("mimetype")[:100] if "mimetype" in names else b""
    except (zipfile.BadZipFile, OSError, KeyError):
        return None  # a broken ZIP: the integrity check reports it as corrupted
    if "xl/workbook.xml" in names or "xl/workbook.bin" in names:
        if "xl/workbook.bin" in names:
            return _refuse("a binary Excel workbook (.xlsb)", AS_SHEET)
        if any(n.lower().endswith("vbaproject.bin") for n in names):
            return _refuse("an Excel workbook with macros", "Save it as .xlsx without macros and upload that.")
        return None
    if "word/document.xml" in names:
        return _refuse("a Word document", AS_PDF)
    if "ppt/presentation.xml" in names:
        return _refuse("a PowerPoint file", AS_PDF)
    if b"opendocument.spreadsheet" in mimetype:
        return _refuse("an OpenDocument spreadsheet", AS_SHEET)
    if b"opendocument" in mimetype:
        return _refuse("an OpenDocument file", AS_PDF)
    if "AndroidManifest.xml" in names or "META-INF/MANIFEST.MF" in names:
        return _refuse("a program", NEVER)
    return _refuse("a ZIP archive", UNPACK)


_FTYP_HEIC = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}
_TEXT_FORMATS = [  # (pattern at the start of a text file, what, advice)
    (rb"<!doctype html|<html", "a web page (HTML)", AS_PDF),
    (rb"<\?xml[^>]*>\s*(<!--.*?-->\s*)*<svg|<svg", "an SVG drawing", AS_PDF),
    (rb"<\?xml", "an XML file", AS_PDF),
    (rb"\{\\rtf", "an RTF document", AS_PDF),
    (rb"#!", "a script", NEVER),
    (rb"%!ps", "a PostScript file", AS_PDF),
    (rb"(received|return-path|mime-version|from|delivered-to): ", "an email", ATTACHMENT),
]


def sniff_unsupported(path: str | Path) -> str | None:
    """A refusal message if the file's content is a format we don't accept, else None."""
    path = Path(path)
    with open(path, "rb") as f:
        head = f.read(HEAD_BYTES)
    if not head:
        return None  # empty: reported by the type check
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return _sniff_ole(path)
    if head.startswith(b"PK\x03\x04"):
        return _sniff_zip(path)
    if head.startswith(b"MZ"):
        return _refuse("a Windows program", NEVER)
    if head.startswith(b"\x7fELF"):
        return _refuse("a Linux program", NEVER)
    if head[:4] in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
                    b"\xca\xfe\xba\xbe"):
        return _refuse("a macOS or Java program", NEVER)
    if head.startswith((b"GIF87a", b"GIF89a")):
        return _refuse("a GIF image", AS_IMAGE)
    if head.startswith(b"BM") and len(head) >= 18 and int.from_bytes(head[14:18], "little") in (12, 40, 52, 56, 108, 124):
        return _refuse("a BMP image", AS_IMAGE)
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return _refuse("a WebP image", AS_IMAGE)
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in _FTYP_HEIC:
            return _refuse("an iPhone HEIC photo", HEIC)
        if brand in (b"avif", b"avis"):
            return _refuse("an AVIF image", AS_IMAGE)
        return _refuse("a video", AS_IMAGE)
    if head.startswith(b"\x00\x00\x00\x0cjP  "):
        return _refuse("a JPEG 2000 image", AS_IMAGE)
    if head.startswith((b"7z\xbc\xaf\x27\x1c", b"Rar!\x1a\x07", b"\x1f\x8b")):
        return _refuse("a compressed archive", UNPACK)

    text = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()  # BOM and leading blank lines
    for pattern, what, advice in _TEXT_FORMATS:
        if re.match(pattern, text, re.S):
            return _refuse(what, advice)
    return None


def unrecognised_message(path: str | Path) -> str:
    """A file whose content matches no supported format (and no known unsupported one)."""
    ext = Path(path).suffix.lower()
    kind = EXT_KIND.get(ext)
    if kind and kind != "csv":
        return (f"The file's content is not {KIND_NAME[kind]}, although its name ends in {ext}. "
                "It may be damaged, or another kind of file renamed.")
    return f"Unrecognised file type. Upload {SUPPORTED_LIST} files."


def mismatch_warning(path: str | Path, kind: str) -> str | None:
    """The name promises one supported type and the content is another (e.g. a PDF named .png):
    accepted, since the content decides, but the uploader is told."""
    ext = Path(path).suffix.lower()
    promised = EXT_KIND.get(ext)
    if promised is None or promised == kind:
        return None
    return f"The name ends in {ext} but the file is {KIND_NAME[kind]}: it was processed as {KIND_NAME[kind]}"
