"""Extract the text of an uploaded file from the Celery task (B15 - Kiran).

1. Download the file from our storage. core-service (B13) stores uploads at
   tenants/{tenant_id}/sources/{source_id}/originals/v{n}/{file}; only that folder is read.
2. Check size and type (the first bytes, not only the name)
3. Run ingestion/extraction/run.py in a new process, with a time limit
4. Return the Markdown text and the report (engine, time and characters per page)
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from django.conf import settings

from ingestion.extraction.base import FILE_TYPES, ExtractionError
from ingestion.storage import RawStorage, originals_prefix

logger = logging.getLogger("ingestion.extract")

EXTRA_SECONDS = 60  # time for the extraction process to start (loading models) and stop
MAGIC = {"pdf": b"%PDF-", "docx": b"PK\x03\x04"}  # how each file type starts


@dataclass
class Extraction:
    markdown: str
    report: dict


def extract_file(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    object_key: str,
    content_type: str,
    *,
    storage: RawStorage,
) -> Extraction:
    file_type = FILE_TYPES.get(content_type)
    if file_type is None:
        raise ExtractionError("This file type is not supported.")
    if not object_key or not object_key.startswith(originals_prefix(tenant_id, source_id)):
        # Only this source's own uploads, never another tenant's or source's file
        logger.warning("Object key outside the source's originals folder: %r", object_key)
        raise ExtractionError("The uploaded file could not be found.")

    with tempfile.TemporaryDirectory(prefix="extract-") as work:
        out = Path(work)
        path = out / f"document.{file_type}"
        storage.download_file(object_key, path, max_bytes=settings.EXTRACTION_MAX_FILE_BYTES)
        with path.open("rb") as file:
            if not file.read(8).startswith(MAGIC[file_type]):
                raise ExtractionError(f"The file is not a valid {file_type.upper()} file.")

        config = {
            "path": str(path),
            "file_type": file_type,
            "strategy": settings.EXTRACTION_STRATEGY,
            "fast_engine": settings.EXTRACTION_FAST_ENGINE,
            "rich_engine": settings.EXTRACTION_RICH_ENGINE,
            "docx_engine": settings.EXTRACTION_DOCX_ENGINE,
            "complex_scripts_to_rich": settings.EXTRACTION_COMPLEX_SCRIPTS_TO_RICH,
            "fallback_ocr": settings.EXTRACTION_FALLBACK_OCR,
            # No secrets here: GEMINI_API_KEY is read from the environment by the engine
            "options": {
                "ocr_languages": settings.EXTRACTION_OCR_LANGUAGES,
                "artifacts_path": settings.DOCLING_ARTIFACTS_PATH,
                "timeout_seconds": settings.EXTRACTION_MAX_SECONDS,
                "gemini_model": settings.GEMINI_MODEL,
                "gemini_pages_per_call": settings.GEMINI_PAGES_PER_CALL,
                "gemini_timeout_seconds": settings.GEMINI_TIMEOUT_SECONDS,
                "gemini_min_seconds_between_calls": settings.GEMINI_MIN_SECONDS_BETWEEN_CALLS,
                "gemini_thinking_level": settings.GEMINI_THINKING_LEVEL,
                "gemini_temperature": settings.GEMINI_TEMPERATURE,
            },
            "max_pages": settings.EXTRACTION_MAX_PAGES,
            "out_dir": str(out),
        }
        config_path = out / "config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        _run(config_path)

        if (out / "error.json").exists():
            raise ExtractionError(json.loads((out / "error.json").read_text())["message"])
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        logger.info(
            "Extracted %s page(s) in %ss: %s (AI tokens in/out: %s/%s, flagged pages: %s)",
            report["page_count"],
            report["seconds"],
            report["pages_per_engine"],
            report.get("input_tokens", 0),
            report.get("output_tokens", 0),
            report.get("flagged_pages", 0),
        )
        return Extraction((out / "document.md").read_text(encoding="utf-8"), report)


def _run(config_path: Path) -> None:
    command = [sys.executable, "-m", "ingestion.extraction.run", str(config_path)]
    process = subprocess.Popen(
        command,
        cwd=settings.BASE_DIR,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        output, _ = process.communicate(timeout=settings.EXTRACTION_MAX_SECONDS + EXTRA_SECONDS)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        process.communicate()
        raise ExtractionError("Reading the document took too long.") from exc
    finally:
        if process.poll() is None:  # e.g. Celery's time limit interrupted us
            process.kill()
            process.wait()

    if process.returncode != 0:
        logger.error("Extraction process failed (exit %s):\n%s", process.returncode, output[-4000:])
        raise ExtractionError(
            "Something went wrong while reading the document. Please try again later."
        )
