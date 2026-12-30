"""Which engines exist and how they are configured (B15 - Kiran).

To add an engine (e.g. a paid PyMuPDF licence with other options, Docling Serve, or a hosted
extraction API): write a class with `name`, `supports()` and `extract()` (see base.Engine),
add it to ENGINES below, and set EXTRACTION_FAST_ENGINE / EXTRACTION_RICH_ENGINE /
EXTRACTION_DOCX_ENGINE in .env.
The fast engine must also have `page_count()` and `analyse()` (base.PageAnalyser) for the
hybrid strategy.
Engines are imported only when used, so a heavy library loads only if its engine is chosen.
"""

from __future__ import annotations

import importlib
import os

from ingestion.extraction.base import Engine

ENGINES = {
    "pymupdf": "ingestion.extraction.pymupdf_engine:PyMuPDFEngine",
    "pypdfium2": "ingestion.extraction.pypdfium2_engine:Pypdfium2Engine",
    "docling": "ingestion.extraction.docling_engine:DoclingEngine",
    "gemini": "ingestion.extraction.gemini_engine:GeminiEngine",
    "table": "ingestion.extraction.table_engine:TableEngine",  # CSV, XLSX (0041)
}


def load_engine(name: str, options: dict | None = None) -> Engine:
    try:
        target = ENGINES[name]
    except KeyError as exc:
        raise ValueError(f"Unknown extraction engine {name!r}; known: {sorted(ENGINES)}") from exc
    module_name, class_name = target.split(":")
    engine_class = getattr(importlib.import_module(module_name), class_name)
    return engine_class(options or {})


def options_from_environment() -> dict:
    """Engine options from the environment, for the tools that run without Django (cli,
    evaluate). The worker itself passes the same options from its settings (extract.py).
    Secrets are not options: engines read them from the environment themselves."""
    return {
        "ocr_languages": os.environ.get("EXTRACTION_OCR_LANGUAGES", "en,hi").split(","),
        "artifacts_path": os.environ.get("DOCLING_ARTIFACTS_PATH") or None,
        "gemini_model": os.environ.get("GEMINI_MODEL") or None,
        "gemini_pages_per_call": os.environ.get("GEMINI_PAGES_PER_CALL") or None,
        "gemini_timeout_seconds": os.environ.get("GEMINI_TIMEOUT_SECONDS") or None,
        "gemini_min_seconds_between_calls": os.environ.get("GEMINI_MIN_SECONDS_BETWEEN_CALLS"),
        "gemini_thinking_level": os.environ.get("GEMINI_THINKING_LEVEL") or None,
        "gemini_temperature": os.environ.get("GEMINI_TEMPERATURE") or None,
    }
