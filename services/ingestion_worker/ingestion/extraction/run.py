"""Run one extraction in this process (B15 - Kiran).

Like the crawler, extraction runs in its own process: a broken or malicious file, or a
library crash, cannot take the worker down, and the time limit can stop it hard.

    python -m ingestion.extraction.run /tmp/extract-xyz/config.json

config.json: {"path", "file_type", "strategy", "fast_engine", "rich_engine", "docx_engine",
              "options", "max_pages", "out_dir", "mode", "pages"}
Secrets (GEMINI_API_KEY) are not in config.json: the engines read them from the environment.

mode (decision 0015):
- "document" (default): the whole document at once -> document.md + report.json
- "first_pass": pass 1 -> document.md + report.json with "rich_pages" (pages left for pass 2)
- "rich_batch": the rich engine reads "pages" -> pages.json ([{number, markdown, engine,
  flags}]) + report.json
error.json ({"message": ...}) when the document cannot be read. Exit code 1 only for
unexpected errors.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ingestion.extraction.base import IMAGE_TYPES, TABLE_TYPES, ExtractionError
from ingestion.extraction.engines import load_engine
from ingestion.extraction.router import Document, extract_document, first_pass, rich_batch


def main(config_path: str) -> int:
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    out = Path(config["out_dir"])
    options = config.get("options") or {}
    mode = config.get("mode") or "document"
    try:
        if mode == "first_pass":
            result = first_pass(
                Path(config["path"]),
                config["file_type"],
                strategy=config["strategy"],
                fast=load_engine(config["fast_engine"], options),
                max_pages=config["max_pages"],
                docx=_docx_engine(config, options),
                complex_scripts_to_rich=bool(config.get("complex_scripts_to_rich")),
            )
            _write_document(out, result.document, rich_pages=result.rich_pages)
        elif mode == "rich_batch":
            pages = rich_batch(
                Path(config["path"]),
                [int(n) for n in config["pages"]],
                strategy=config["strategy"],
                fast=load_engine(config["fast_engine"], options),
                rich=load_engine(config["rich_engine"], options),
                fallback_ocr=_fallback_ocr(config, options),
            )
            found = [
                {"number": p.number, "markdown": p.markdown, "engine": p.engine, "flags": p.flags}
                for p in pages
            ]
            (out / "pages.json").write_text(json.dumps(found), encoding="utf-8")
            report = Document("", pages).report()
            (out / "report.json").write_text(json.dumps(report), encoding="utf-8")
        else:
            document = extract_document(
                Path(config["path"]),
                config["file_type"],
                strategy=config["strategy"],
                fast=load_engine(config["fast_engine"], options),
                rich=load_engine(config["rich_engine"], options),
                max_pages=config["max_pages"],
                docx=_docx_engine(config, options),
                complex_scripts_to_rich=bool(config.get("complex_scripts_to_rich")),
                fallback_ocr=_fallback_ocr(config, options),
            )
            _write_document(out, document)
    except ExtractionError as exc:
        (out / "error.json").write_text(json.dumps({"message": str(exc)}), encoding="utf-8")
        return 0
    return 0


def _write_document(out: Path, document: Document, **extra) -> None:
    (out / "document.md").write_text(document.markdown, encoding="utf-8")
    report = {**document.report(), **extra}
    (out / "report.json").write_text(json.dumps(report), encoding="utf-8")


def _docx_engine(config: dict, options: dict):
    """The engine that reads a whole non-PDF file, loaded only for that file type (it may be
    heavy, e.g. Docling): DOCX -> EXTRACTION_DOCX_ENGINE; CSV/XLSX -> the table engine;
    pictures -> Gemini, whatever the rich engine is, since only it can describe a photo
    (decision 0041)."""
    file_type = config["file_type"]
    if file_type in TABLE_TYPES:
        return load_engine("table", options)
    if file_type in IMAGE_TYPES:
        return load_engine("gemini", options)
    if file_type != "docx":
        return None
    name = config.get("docx_engine") or config["rich_engine"]
    return load_engine(name, options)


def _fallback_ocr(config: dict, options: dict):
    """The backup OCR engine for scanned pages the rich engine could not read (rich_first)."""
    name = config.get("fallback_ocr") or "none"
    rich_pass = config.get("mode") == "rich_batch"  # pass 2 of every strategy (0015)
    if (config["strategy"] != "rich_first" and not rich_pass) or name == "none":
        return None
    return load_engine(name, options)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
