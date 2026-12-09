"""Extract one local file and print what happened (B15 - Kiran). For manual checks only.

python -m ingestion.extraction.cli sample.pdf [--strategy hybrid|fast|rich]
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from ingestion.extraction.base import ExtractionError
from ingestion.extraction.engines import load_engine
from ingestion.extraction.router import extract_document


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract a PDF or DOCX file to Markdown.")
    parser.add_argument("path", type=Path)
    parser.add_argument("--strategy", default=os.environ.get("EXTRACTION_STRATEGY", "hybrid"))
    parser.add_argument("--chars", type=int, default=800, help="How much text to print")
    args = parser.parse_args()

    file_type = {".pdf": "pdf", ".docx": "docx"}.get(args.path.suffix.lower())
    if file_type is None:
        parser.error("Only .pdf and .docx files are supported.")
    options = {
        "ocr_languages": os.environ.get("EXTRACTION_OCR_LANGUAGES", "en,hi").split(","),
        "artifacts_path": os.environ.get("DOCLING_ARTIFACTS_PATH") or None,
    }
    try:
        document = extract_document(
            args.path,
            file_type,
            strategy=args.strategy,
            fast=load_engine(os.environ.get("EXTRACTION_FAST_ENGINE", "pymupdf"), options),
            rich=load_engine(os.environ.get("EXTRACTION_RICH_ENGINE", "docling"), options),
            max_pages=int(os.environ.get("EXTRACTION_MAX_PAGES", "500")),
        )
    except ExtractionError as exc:
        print(f"Could not extract: {exc}")
        return 1

    report = document.report()
    print(f"{report['page_count']} page(s) in {report['seconds']}s: {report['pages_per_engine']}")
    for page in report["pages"]:
        reasons = ", ".join(page["reasons"]) or "-"
        print(
            f"  page {page['number']}: {page['engine']:8} {page['seconds']:6.2f}s "
            f"{page['chars']:6} chars  ({reasons})"
        )
    print("\n" + document.markdown[: args.chars])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
