# 0007 - Document extraction (B15)

- **Status:** Accepted for development; the evaluation report (B15 part 2) decides the final
  strategy, and the licences are bought before production
- **Date:** 2026-12-07
- **Task:** B15 - PDF and DOCX to clean text, PyMuPDF + Docling

## Context
File sources (PDF, DOCX) must become clean text for chunking (B16). Simple digital pages are
easy and must be fast; tables, multi-column layouts and scanned pages need a layout model and
OCR. Our users include Hindi speakers.

## Decisions
1. **Engines behind one interface** (`ingestion/extraction/`): a *fast* engine (PyMuPDF, or
   pypdfium2 as the free alternative) and a *rich* engine (Docling). Each engine is one file with `supports()` and `extract()`;
   `engines.ENGINES` lists them and `.env` chooses (`EXTRACTION_FAST_ENGINE`,
   `EXTRACTION_RICH_ENGINE`). Engines are imported only when used.
2. **Strategy** (`EXTRACTION_STRATEGY`): `hybrid` (default), `fast` or `rich`.
   Hybrid looks at every PDF page with the fast engine and sends a page to the rich engine
   when it has **tables**, **two or more columns**, or **under 50 characters of text**
   (a scanned page, read with OCR). DOCX always goes to the rich engine (PyMuPDF cannot open
   DOCX; only its paid Pro edition can). pypdfium2 cannot detect tables, so with it a table
   page goes to the rich engine only if it also has little text.
3. **Output:** one Markdown document per file, with `<!-- page N -->` before each PDF page
   (for citations later), stored as `.../v{version}/extracted/document.md`, plus
   `extraction.json` (engine, seconds and characters per page).
4. **Safety:** extraction runs in its own process with a time limit (10 min), like the
   crawler. The worker only reads the source's own uploads, which core-service (B13) stores at
   `tenants/{tenant_id}/sources/{source_id}/originals/v{n}/{file}`; it checks the file's
   first bytes (`%PDF-` / ZIP for DOCX) and limits size (**25 MB**, the same as core's
   `KNOWLEDGE_MAX_UPLOAD_BYTES`, also in the contract) and pages (500).
   The worker reads the file with `object_key` through the S3 API (internal endpoint), not
   with `download_url`: a pre-signed URL may point to the public endpoint, which is not
   reachable from inside Docker, and the folder check above needs the key anyway. Broken, password-protected,
   empty and oversized files fail with a plain message for the client.
5. **OCR:** EasyOCR through Docling, languages `EXTRACTION_OCR_LANGUAGES` (default `en,hi`).
   The same setting is passed to the image build (`OCR_LANGUAGES`), which downloads exactly
   those OCR models; after changing it, rebuild the worker.
6. **Image:** PyTorch CPU-only (the default build adds about 2 GB of GPU libraries); Docling's
   models (layout, tables, EasyOCR en + hi) are downloaded when the image is built
   (`DOCLING_ARTIFACTS_PATH=/opt/docling-models`), never while jobs run.

## Licences (important before production)
- **PyMuPDF: AGPL-3.0 or commercial (Artifex).** The free version is used for development and
  testing only. Running it in our closed SaaS for clients needs the **commercial licence**
  (to be bought before production), or a switch of the fast engine.
- **Docling: MIT**, free for commercial use. Its models have their own licences (to check
  in the report). A hosted option later is Docling Serve; Docling ships a client for it
  (`docling.service_client`), which would become a new engine file.
- **Switching later** (paid licence, hosted API, other library): add an engine file, register
  it in `engines.ENGINES`, change `.env`. The router, storage, tasks and tests stay as they are.

## Still to do (B15 part 2, "Done when")
- Evaluate on 30-50 real public, non-confidential documents, kept outside the repo:
  PyMuPDF only, pypdfium2 only, Docling only, hybrid with each fast engine; speed (seconds per page)
  and quality (word error rate against hand-written reference texts for 10-15 documents, and a
  1-5 score for tables and reading order). Report in `docs/reports/b15-extraction.md`.
- Real documents are **never committed** (public repo, personal and copyrighted content).

## Consequences
- The worker image grows by about 1.5-2 GB; the first build takes longer.
- Docling needs about 2-4 GB of memory per extraction, so the worker runs **one job at a
  time** (`--concurrency 1`). More throughput later = more worker containers, or Docling in
  its own worker (the evaluation will show).
- Deleting a source (`ingestion.delete_source`) removes everything under the source's folder,
  including `originals/`.
