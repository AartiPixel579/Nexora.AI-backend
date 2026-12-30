"""Table engine: CSV and Excel (XLSX) files as knowledge (decision 0041 - Aarti).

Every row becomes one line that names its columns, so each line can be found and
understood on its own, also when the chunker splits a long sheet:

    ## Sheet: Prices
    Row 2: Plan: Basic | Price: 499 | Users: 5

The first non-empty row is the header (empty header cells become "Column C"). Excel: every
sheet, with the values Excel last calculated (not the formulas). Very big files are read up
to MAX_CELLS cells; the text then says so.

No AI call, no network: CSV with Python's own reader, XLSX with openpyxl in read-only mode
(it streams the file, so a huge sheet does not fill the memory).
"""

from __future__ import annotations

import csv
import io
import time
from datetime import date, datetime
from datetime import time as day_time
from pathlib import Path

from ingestion.extraction.base import TABLE_TYPES, ExtractedPage, ExtractionError

MAX_CELLS = 200_000  # about 10,000 rows of 20 columns
MAX_CELL_CHARS = 500  # a longer cell is cut (keeps one row on one readable line)
ENCODINGS = ("utf-8-sig", "cp1252")  # Excel saves CSV as UTF-8 (with BOM) or Windows-1252


class TableEngine:
    name = "table"

    def __init__(self, options: dict | None = None):
        self.max_cells = int((options or {}).get("table_max_cells") or MAX_CELLS)

    def supports(self, file_type: str) -> bool:
        return file_type in TABLE_TYPES

    def extract(
        self, path: Path, file_type: str, pages: list[int] | None = None
    ) -> list[ExtractedPage]:
        started = time.perf_counter()
        if file_type == "csv":
            sheets = [(None, _csv_rows(path))]
        elif file_type == "xlsx":
            sheets = _xlsx_sheets(path)
        else:
            raise ExtractionError("This file type is not supported.")
        markdown = _markdown(sheets, self.max_cells)
        return [ExtractedPage(None, markdown, self.name, time.perf_counter() - started)]


def _csv_rows(path: Path):
    data = path.read_bytes()
    for encoding in ENCODINGS:
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover - cp1252 decodes almost anything
        raise ExtractionError("The CSV file could not be read (unknown text encoding).")
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel  # one column, or too little to tell: commas
    return csv.reader(io.StringIO(text), dialect)


def _xlsx_sheets(path: Path):
    import openpyxl
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except (InvalidFileException, KeyError, OSError, ValueError) as exc:
        raise ExtractionError("The Excel file could not be opened.") from exc
    except Exception as exc:  # zipfile.BadZipFile and other broken files
        raise ExtractionError("The Excel file could not be opened.") from exc
    return [
        (sheet.title, sheet.iter_rows(values_only=True))
        for sheet in book.worksheets
        if getattr(sheet, "sheet_state", "visible") == "visible"
    ]


def _markdown(sheets, max_cells: int) -> str:
    lines: list[str] = []
    cells = 0
    for title, rows in sheets:
        header: list[str] | None = None
        sheet_lines: list[str] = []
        for number, row in enumerate(rows, start=1):
            values = [_cell(value) for value in row]
            if not any(values):
                continue
            if header is None:
                header = [value or f"Column {_column_letter(i)}" for i, value in enumerate(values)]
                continue
            cells += len(values)
            if cells > max_cells:
                sheet_lines.append(f"(Only the first {max_cells} cells of this file were read.)")
                break
            pairs = [f"{_name(header, i)}: {value}" for i, value in enumerate(values) if value]
            sheet_lines.append(f"Row {number}: " + " | ".join(pairs))
        if header is not None and not sheet_lines:  # only a header row: keep its words
            sheet_lines.append("Columns: " + " | ".join(header))
        if sheet_lines:
            if title is not None:
                lines.append(f"## Sheet: {title}")
            lines.extend(sheet_lines)
            lines.append("")
        if cells > max_cells:
            break
    if not lines:
        raise ExtractionError("No readable text was found in this source.")
    return "\n".join(lines).strip() + "\n"


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, datetime):
        text = value.date().isoformat() if value.time() == day_time() else value.isoformat()
    elif isinstance(value, (date, day_time)):
        text = value.isoformat()
    else:
        text = str(value)
    text = " ".join(text.split())  # one line per row
    return text[:MAX_CELL_CHARS]


def _name(header: list[str], index: int) -> str:
    return header[index] if index < len(header) else f"Column {_column_letter(index)}"


def _column_letter(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters
