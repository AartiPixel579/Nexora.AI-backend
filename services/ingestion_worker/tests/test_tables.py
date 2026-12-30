"""CSV and Excel files as knowledge: the table engine (decision 0041). No network."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from ingestion.extraction.base import Engine, ExtractionError
from ingestion.extraction.engines import load_engine
from ingestion.extraction.table_engine import TableEngine
from tests.documents import make_xlsx


def read(path, file_type, **options) -> str:
    (page,) = TableEngine(options).extract(path, file_type)
    assert page.number is None and page.engine == "table"
    return page.markdown


def csv_file(tmp_path, text: str, encoding="utf-8"):
    path = tmp_path / "a.csv"
    path.write_bytes(text.encode(encoding))
    return path


def test_engine_is_registered_for_csv_and_xlsx():
    engine = load_engine("table")
    assert isinstance(engine, Engine)
    assert engine.supports("csv") and engine.supports("xlsx") and not engine.supports("pdf")


def test_every_row_names_its_columns(tmp_path):
    path = csv_file(tmp_path, "Plan,Price,Users\nBasic,499,5\nPro,1999,25\n")

    assert read(path, "csv") == (
        "Row 2: Plan: Basic | Price: 499 | Users: 5\nRow 3: Plan: Pro | Price: 1999 | Users: 25\n"
    )


@pytest.mark.parametrize("delimiter", [";", "\t", "|"])
def test_other_delimiters_are_recognised(tmp_path, delimiter):
    path = csv_file(tmp_path, f"Plan{delimiter}Price\nBasic{delimiter}499\nPro{delimiter}999\n")
    assert "Row 2: Plan: Basic | Price: 499" in read(path, "csv")


def test_excel_csv_with_bom_and_windows_encoding(tmp_path):
    assert "Name: Café" in read(csv_file(tmp_path, "\ufeffName\nCafé\n"), "csv")
    assert "Name: Müller" in read(csv_file(tmp_path, "Name\nMüller\n", "cp1252"), "csv")


def test_empty_cells_rows_and_headers(tmp_path):
    path = csv_file(tmp_path, "\n\nPlan,,Price\nBasic,x,\n,,\nPro,,999\n")

    assert read(path, "csv") == "Row 4: Plan: Basic | Column B: x\nRow 6: Plan: Pro | Price: 999\n"


def test_quoted_cells_with_commas_and_newlines_stay_one_line(tmp_path):
    path = csv_file(tmp_path, 'Q,A\n"Hours, weekdays","9 to 5\nSat 10 to 2"\n')
    assert read(path, "csv") == "Row 2: Q: Hours, weekdays | A: 9 to 5 Sat 10 to 2\n"


def test_only_a_header_keeps_its_words(tmp_path):
    assert read(csv_file(tmp_path, "Plan,Price\n"), "csv") == "Columns: Plan | Price\n"


def test_an_empty_file_has_no_text(tmp_path):
    with pytest.raises(ExtractionError, match="No readable text"):
        read(csv_file(tmp_path, "\n,,\n"), "csv")


def test_very_big_files_are_read_up_to_the_limit(tmp_path):
    rows = "\n".join(f"item{i},{i}" for i in range(100))
    text = read(csv_file(tmp_path, "Name,Number\n" + rows), "csv", table_max_cells=10)
    assert text.count("Row ") == 5
    assert text.rstrip().endswith("(Only the first 10 cells of this file were read.)")


def test_every_visible_sheet_of_an_excel_file(tmp_path):
    path = make_xlsx(
        tmp_path / "a.xlsx",
        {
            "Prices": [["Plan", "Price", "Since"], ["Basic", 499.0, datetime(2026, 1, 5)]],
            "Hours": [["Day", "Open"], ["Mon", "9-5"], ["Sun", True]],
            "Internal": [["Secret", "x"], ["a", "b"]],
        },
        hidden=("Internal",),
    )

    assert read(path, "xlsx") == (
        "## Sheet: Prices\nRow 2: Plan: Basic | Price: 499 | Since: 2026-01-05\n\n"
        "## Sheet: Hours\nRow 2: Day: Mon | Open: 9-5\nRow 3: Day: Sun | Open: yes\n"
    )


def test_formulas_give_their_last_calculated_value(tmp_path):
    """openpyxl does not calculate: a file saved by Excel has the value; ours has none."""
    path = make_xlsx(tmp_path / "a.xlsx", {"S": [["A", "B"], [2, "=A2*2"], [date(2026, 2, 1)]]})
    assert read(path, "xlsx") == "## Sheet: S\nRow 2: A: 2\nRow 3: A: 2026-02-01\n"


def test_a_broken_excel_file_is_a_plain_message(tmp_path):
    path = tmp_path / "a.xlsx"
    path.write_bytes(b"PK\x03\x04 not really a zip")
    with pytest.raises(ExtractionError, match="could not be opened"):
        read(path, "xlsx")
