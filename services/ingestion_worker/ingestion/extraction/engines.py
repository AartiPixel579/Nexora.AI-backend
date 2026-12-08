"""Which engines exist and how they are configured (B15 - Kiran).

To add an engine (e.g. a paid PyMuPDF licence with other options, Docling Serve, or a hosted
extraction API): write a class with `name`, `supports()` and `extract()` (see base.Engine),
add it to ENGINES below, and set EXTRACTION_FAST_ENGINE / EXTRACTION_RICH_ENGINE in .env.
The fast engine must also have `page_count()` and `analyse()` (base.PageAnalyser) for the
hybrid strategy.
Engines are imported only when used, so a heavy library loads only if its engine is chosen.
"""

from __future__ import annotations

import importlib

from ingestion.extraction.base import Engine

ENGINES = {
    "pymupdf": "ingestion.extraction.pymupdf_engine:PyMuPDFEngine",
    "pypdfium2": "ingestion.extraction.pypdfium2_engine:Pypdfium2Engine",
    "docling": "ingestion.extraction.docling_engine:DoclingEngine",
}


def load_engine(name: str, options: dict | None = None) -> Engine:
    try:
        target = ENGINES[name]
    except KeyError as exc:
        raise ValueError(f"Unknown extraction engine {name!r}; known: {sorted(ENGINES)}") from exc
    module_name, class_name = target.split(":")
    engine_class = getattr(importlib.import_module(module_name), class_name)
    return engine_class(options or {})
