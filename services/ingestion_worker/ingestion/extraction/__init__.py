"""Document extraction: PDF and DOCX -> clean Markdown text (B15 - Kiran).

Engines are swappable (decision 0007). Today: PyMuPDF or pypdfium2 (fast, digital PDF
pages) and Docling (tables, columns, scanned pages with OCR, DOCX). To use a paid licence or
a hosted API later, add an engine file and one line in engines.ENGINES, then change
EXTRACTION_*_ENGINE in .env.
"""
