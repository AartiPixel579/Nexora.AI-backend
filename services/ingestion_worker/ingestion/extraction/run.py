"""Run one extraction in this process (B15 - Kiran).

Like the crawler, extraction runs in its own process: a broken or malicious file, or a
library crash, cannot take the worker down, and the time limit can stop it hard.

    python -m ingestion.extraction.run /tmp/extract-xyz/config.json

config.json: {"path", "file_type", "strategy", "fast_engine", "rich_engine", "docx_engine",
              "options", "max_pages", "out_dir"}
Secrets (GEMINI_API_KEY) are not in config.json: the engines read them from the environment.
Writes into out_dir: document.md + report.json, or error.json ({"message": ...}) when the
document cannot be read. Exit code 1 only for unexpected errors.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ingestion.extraction.base import ExtractionError
from ingestion.extraction.engines import load_engine
from ingestion.extraction.router import extract_document


def main(config_path: str) -> int:
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    out = Path(config["out_dir"])
    options = config.get("options") or {}
    try:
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
    except ExtractionError as exc:
        (out / "error.json").write_text(json.dumps({"message": str(exc)}), encoding="utf-8")
        return 0
    (out / "document.md").write_text(document.markdown, encoding="utf-8")
    (out / "report.json").write_text(json.dumps(document.report()), encoding="utf-8")
    return 0


def _docx_engine(config: dict, options: dict):
    """The DOCX engine only when the file is a DOCX (it may be heavy, e.g. Docling)."""
    if config["file_type"] != "docx":
        return None
    name = config.get("docx_engine") or config["rich_engine"]
    return load_engine(name, options)


def _fallback_ocr(config: dict, options: dict):
    """The backup OCR engine for scanned pages the rich engine could not read (rich_first)."""
    name = config.get("fallback_ocr") or "none"
    if config["strategy"] != "rich_first" or name == "none":
        return None
    return load_engine(name, options)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
