"""Docling engine: tables, columns, scanned pages (OCR) and DOCX (B15 - Kiran).

Licence: Docling is MIT (free for commercial use). Its models are downloaded when the worker
image is built (DOCLING_ARTIFACTS_PATH), so nothing is downloaded while jobs run.
OCR: EasyOCR with EXTRACTION_OCR_LANGUAGES (default English + Hindi).
"""

from __future__ import annotations

import time
from pathlib import Path

from ingestion.extraction.base import ExtractedPage, ExtractionError


class DoclingEngine:
    name = "docling"

    def __init__(self, options: dict | None = None):
        options = options or {}
        self.ocr_languages = options.get("ocr_languages") or ["en", "hi"]
        self.artifacts_path = options.get("artifacts_path") or None
        self.page_timeout = float(options.get("timeout_seconds") or 600)
        self._converter = None

    def supports(self, file_type: str) -> bool:
        return file_type in {"pdf", "docx"}

    def extract(
        self, path: Path, file_type: str, pages: list[int] | None = None
    ) -> list[ExtractedPage]:
        from docling.datamodel.base_models import ConversionStatus

        converter = self._get_converter()
        results: list[ExtractedPage] = []
        if file_type == "docx" or not pages:
            started = time.perf_counter()
            result = converter.convert(path, raises_on_error=False)
            _check(result, ConversionStatus)
            return self._pages(result.document, file_type, None, time.perf_counter() - started)

        # Only the chosen PDF pages, in runs of neighbouring pages (one convert per run)
        for first, last in _runs(sorted(pages)):
            started = time.perf_counter()
            result = converter.convert(path, page_range=(first, last), raises_on_error=False)
            _check(result, ConversionStatus)
            wanted = [n for n in pages if first <= n <= last]
            results += self._pages(
                result.document, file_type, wanted, time.perf_counter() - started
            )
        return results

    def _pages(self, document, file_type, wanted, seconds) -> list[ExtractedPage]:
        if file_type == "docx":
            return [ExtractedPage(None, document.export_to_markdown().strip(), self.name, seconds)]
        present = sorted(document.pages)
        numbers = wanted or present
        share = seconds / max(1, len(numbers))
        # Docling keeps the PDF's own page numbers; if it ever numbers a page range from 1,
        # match the pages in order instead
        sources = numbers if set(numbers) <= set(present) else present[: len(numbers)]
        return [
            ExtractedPage(n, document.export_to_markdown(page_no=s).strip(), self.name, share)
            for n, s in zip(numbers, sources, strict=False)
        ]

    def _get_converter(self):
        if self._converter is None:
            from docling.datamodel.base_models import InputFormat
            from docling.datamodel.pipeline_options import EasyOcrOptions, PdfPipelineOptions
            from docling.document_converter import (
                DocumentConverter,
                PdfFormatOption,
                WordFormatOption,
            )

            pipeline = PdfPipelineOptions(
                do_ocr=True,
                do_table_structure=True,
                ocr_options=EasyOcrOptions(lang=self.ocr_languages),
                document_timeout=self.page_timeout,
            )
            if self.artifacts_path:
                pipeline.artifacts_path = self.artifacts_path
            self._converter = DocumentConverter(
                allowed_formats=[InputFormat.PDF, InputFormat.DOCX],
                format_options={
                    InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline),
                    InputFormat.DOCX: WordFormatOption(),
                },
            )
        return self._converter


def _check(result, statuses) -> None:
    if result.status not in (statuses.SUCCESS, statuses.PARTIAL_SUCCESS):
        raise ExtractionError("The document could not be read.")


def _runs(numbers: list[int]) -> list[tuple[int, int]]:
    """[1, 2, 3, 7, 8] -> [(1, 3), (7, 8)]"""
    runs: list[tuple[int, int]] = []
    for number in numbers:
        if runs and number == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], number)
        else:
            runs.append((number, number))
    return runs
