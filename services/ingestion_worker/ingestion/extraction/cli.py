"""Extract one local file and print what happened (B15 - Kiran). For manual checks only.

python -m ingestion.extraction.cli sample.pdf [--strategy hybrid|fast|rich|rich_first]
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from ingestion.extraction.base import ExtractionError
from ingestion.extraction.engines import load_engine, options_from_environment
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
    options = options_from_environment()
    docx = None
    if file_type == "docx":
        docx = load_engine(os.environ.get("EXTRACTION_DOCX_ENGINE", "docling"), options)
    try:
        document = extract_document(
            args.path,
            file_type,
            strategy=args.strategy,
            fast=load_engine(os.environ.get("EXTRACTION_FAST_ENGINE", "pymupdf"), options),
            rich=load_engine(os.environ.get("EXTRACTION_RICH_ENGINE", "docling"), options),
            max_pages=int(os.environ.get("EXTRACTION_MAX_PAGES", "500")),
            docx=docx,
            fallback_ocr=(
                load_engine(os.environ["EXTRACTION_FALLBACK_OCR"], options)
                if os.environ.get("EXTRACTION_FALLBACK_OCR", "none") != "none"
                else None
            ),
            complex_scripts_to_rich=os.environ.get("EXTRACTION_COMPLEX_SCRIPTS_TO_RICH", "")
            .lower()
            .strip()
            in {"1", "true", "yes"},
        )
    except ExtractionError as exc:
        print(f"Could not extract: {exc}")
        return 1

    report = document.report()
    print(f"{report['page_count']} page(s) in {report['seconds']}s: {report['pages_per_engine']}")
    if report["input_tokens"] or report["output_tokens"]:
        print(f"AI tokens: {report['input_tokens']} in, {report['output_tokens']} out")
    for page in report["pages"]:
        reasons = ", ".join(page["reasons"]) or "-"
        flags = f"  CHECK: {', '.join(page['flags'])}" if page["flags"] else ""
        print(
            f"  page {page['number']}: {page['engine']:8} {page['seconds']:6.2f}s "
            f"{page['chars']:6} chars  ({reasons}){flags}"
        )
    print("\n" + document.markdown[: args.chars])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
