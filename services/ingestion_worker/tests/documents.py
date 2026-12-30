"""Small test documents, made in code (no real documents in the repo)."""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf

PARAGRAPH = (
    "Our refund policy: refunds are paid within 14 days after we receive the returned item. "
    "Contact support if the payment has not arrived after that time."
)


def digital_page(document, text: str = PARAGRAPH, title: str = "Refund policy") -> None:
    page = document.new_page()
    page.insert_text((72, 72), title, fontsize=16)
    page.insert_textbox(pymupdf.Rect(72, 100, 520, 400), text, fontsize=11)


def table_page(document) -> None:
    page = document.new_page()
    page.insert_text((72, 60), "Price list", fontsize=16)
    rows = [("Plan", "Price"), ("Basic", "10 EUR"), ("Pro", "25 EUR"), ("Team", "60 EUR")]
    x0, y0, width, height = 72, 90, 200, 24
    for row, cells in enumerate(rows):
        for column, text in enumerate(cells):
            rect = pymupdf.Rect(
                x0 + column * width,
                y0 + row * height,
                x0 + (column + 1) * width,
                y0 + (row + 1) * height,
            )
            page.draw_rect(rect, color=(0, 0, 0), width=1)
            page.insert_text((rect.x0 + 6, rect.y1 - 7), text, fontsize=11)


def two_column_page(document) -> None:
    page = document.new_page()
    left = pymupdf.Rect(50, 60, 285, 780)
    right = pymupdf.Rect(310, 60, 545, 780)
    for index in range(4):
        page.insert_textbox(
            pymupdf.Rect(left.x0, left.y0 + index * 150, left.x1, left.y0 + index * 150 + 130),
            f"Left column paragraph {index + 1}. " + PARAGRAPH,
            fontsize=10,
        )
        page.insert_textbox(
            pymupdf.Rect(right.x0, right.y0 + index * 150, right.x1, right.y0 + index * 150 + 130),
            f"Right column paragraph {index + 1}. " + PARAGRAPH,
            fontsize=10,
        )


def scanned_page(document, text: str = "Refund within 14 days") -> None:
    """A page that is only a picture of text, like a scan (no text layer)."""
    source = pymupdf.open()
    page = source.new_page(width=595, height=300)
    page.insert_text((40, 150), text, fontsize=36)
    picture = page.get_pixmap(dpi=150).tobytes("png")
    target = document.new_page(width=595, height=300)
    target.insert_image(target.rect, stream=picture)


def make_pdf(path: Path, *builders) -> Path:
    document = pymupdf.open()
    for build in builders:
        build(document)
    document.save(path)
    return path


def make_encrypted_pdf(path: Path) -> Path:
    document = pymupdf.open()
    digital_page(document)
    document.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="secret")
    return path


def make_docx(path: Path) -> Path:
    import docx

    document = docx.Document()
    document.add_heading("Refund policy", 1)
    document.add_paragraph(PARAGRAPH)
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Plan", "Price"
    table.cell(1, 0).text, table.cell(1, 1).text = "Basic", "10 EUR"
    buffer = io.BytesIO()
    document.save(buffer)
    path.write_bytes(buffer.getvalue())
    return path


def make_xlsx(path: Path, sheets: dict[str, list[list]], hidden: tuple[str, ...] = ()) -> Path:
    """An Excel file: {sheet title: rows} (decision 0041)."""
    import openpyxl

    book = openpyxl.Workbook()
    book.remove(book.active)
    for title, rows in sheets.items():
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
        if title in hidden:
            sheet.sheet_state = "hidden"
    book.save(path)
    return path
