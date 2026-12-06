"""Spreadsheet parsing (XLSX, XLS, CSV); every sheet becomes one 'page'."""
import json
from pathlib import Path
from typing import Iterator

import pandas as pd

from .router import ExtractedPage, ExtractionError

MAX_ROWS = 50_000


def _frame_to_page(df: pd.DataFrame, page_no: int, label: str | None) -> ExtractedPage:
    df = df.dropna(how="all").dropna(axis=1, how="all").head(MAX_ROWS)
    df.columns = [str(c).strip() for c in df.columns]
    # via JSON so dates become ISO strings and NaN becomes null (safe for the JSON column)
    rows = json.loads(df.to_json(orient="records", date_format="iso"))
    text = df.to_csv(index=False, sep="|")
    return ExtractedPage(page_no=page_no, text=text, method="table", label=label,
                         tables=[{"columns": list(df.columns), "rows": rows}])


def _read_csv(path: Path) -> pd.DataFrame:
    last_err = None
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return pd.read_csv(path, sep=None, engine="python", encoding=enc)
        except UnicodeDecodeError as e:
            last_err = e
        except (pd.errors.ParserError, pd.errors.EmptyDataError) as e:
            raise ExtractionError(f"Malformed CSV: {e}") from e
    raise ExtractionError(f"Could not decode CSV: {last_err}")


def extract_sheet(path: str | Path, kind: str) -> Iterator[ExtractedPage]:
    path = Path(path)
    if kind == "csv":
        yield _frame_to_page(_read_csv(path), 1, None)  # never the stored (random) file name
        return

    engine = "openpyxl" if kind == "xlsx" else "xlrd"
    try:
        sheets = pd.read_excel(path, sheet_name=None, engine=engine)
    except Exception as e:
        raise ExtractionError(f"Corrupted or unreadable {kind.upper()}: {e}") from e
    if not sheets:
        raise ExtractionError("Workbook has no sheets")
    for i, (name, df) in enumerate(sheets.items(), start=1):
        yield _frame_to_page(df, i, str(name))
