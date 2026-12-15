# 0018 - Document reading engines: PyMuPDF + Gemini, Docling for DOCX (B15)

- **Status:** Proposed (Kiran), to be reviewed by Aarti and approved by the manager (cost,
  Google Cloud account)
- **Date:** 2026-12-14
- **Amended:** 2026-12-15, privacy and data location (point 7, agreed with Aarti; the final
  wording for clients comes from the manager and legal)
- **Task:** B15 part 2 - the evaluation decides the engines
- **Changes:** decision 0007, points 2 and 5 (for PDF files). Evidence:
  `docs/reports/b15-extraction.md`

## Context
0007 chose PyMuPDF for simple PDF pages and Docling (with EasyOCR) for tables, columns and
scanned pages, and asked an evaluation to decide. On 37 public test documents (B15 report):
- **Docling's OCR is not usable on CPU:** 72% word errors on scans, 2 of 5 generated scans
  with no text at all, **244 s per scanned page**, 3.2 GB of memory per worker (it also froze
  an 8 GB laptop). On Hindi text pages it was worse than PyMuPDF (67% vs 49% errors).
- **PyMuPDF** is exact and instant on normal text pages (0% errors, 0.04 s per page), but
  mixes up columns (55% errors), reads Hindi badly (49%) and cannot read scans.
- **Gemini** (`gemini-3.1-flash-lite`, reading the page image) had **0% word errors on every
  type** (scans, tables, columns, Hindi), read all 34 PDFs, at ~1.5 s per page, 560 MB of
  memory and **~$1.04 per 1,000 pages it reads** (~$0.89 per 1,000 uploaded pages in hybrid).
  It also keeps headings, lists and tables as Markdown.

The product targets many languages; Gemini reads them without a model per language.

## Decisions
1. **Engines.** PyMuPDF = fast engine (text layer, page analysis, instant first version).
   **Gemini = rich engine** for PDF pages (`EXTRACTION_RICH_ENGINE=gemini`). **Docling only for
   DOCX** (`EXTRACTION_DOCX_ENGINE=docling`, Gemini does not accept DOCX) and as an optional
   backup OCR (`EXTRACTION_FALLBACK_OCR=docling|none`, default `none`). pypdfium2 stays in the
   registry as the licence-free fast engine (see open question 1).
2. **Strategy: Gemini first** (`EXTRACTION_STRATEGY=rich_first`), as the team asked: Gemini
   reads every PDF page; per page a backup is used only where needed:
   - Gemini gave no usable text (failed, empty, stopped by its filters) and the page has a
     text layer: PyMuPDF's text (`rich_failed`).
   - Gemini's text misses most words of the page's text layer: Gemini **checks** PyMuPDF's
     text against the page (`check()`); if the corrected text agrees, it is used (`checked`),
     otherwise PyMuPDF's words are kept and the page is flagged `needs_review`. Not for
     complex scripts, whose text layers are the wrong ones.
   - Gemini failed on a scanned page: backup OCR if switched on, else the page waits for a
     later re-read.
   **`hybrid` stays available** and is the measured setup (Gemini only for pages with tables,
   columns, little text, a page-sized scan picture under the text, or a complex script). It
   costs about half; Gemini-first adds structure on clean pages. The Gemini-first evaluation
   run confirms the choice before production.
3. **How Gemini is called.** Only the needed pages, cut out as a small PDF, 5 per call
   (`GEMINI_PAGES_PER_CALL`); an overloaded or timed-out call with several pages is split down
   to single pages. Retries with Gemini's own pause (RetryInfo) or 5-60 s; every retry and
   every unusable answer is logged with the reason. The prompt asks for an exact copy in the
   original language and script, reading order, Markdown structure, text in pictures, and no
   summaries or corrections. Every page is checked and flagged (`missing`, `empty`,
   `cut_off`, `stopped_<reason>`, `text_layer_differs`). Tokens are recorded per page.
4. **Where Gemini runs.** Development and tests: the Gemini API **free tier with public test
   documents only** (Google may use free-tier data). Production: **Vertex AI** (paid, data not
   used for training, in-region processing; `GEMINI_USE_VERTEX=true`, project, region), with
   the servers' Google service account. The key is read from the environment only, never
   written into job files, never committed.
5. **Fast-first stays (0015).** Pass 1 = PyMuPDF text (searchable at once); pass 2 = Gemini.
   With Gemini first, pass 2 reads **all** pages instead of the difficult ones only: a small
   change to `docs/contracts/celery-tasks.md`, as a separate contract PR for Aarti. Statuses
   and page counters do not change. Pages flagged `rich_failed` are re-read later (B15 part 3).
6. **Cost control.** Only Gemini pages cost money; tokens per page are logged and summed per
   document. Core counts paid pages per tenant for plan quotas (later, with Aarti). Budget
   alert on the Google Cloud project.

7. **Privacy and data location** (amendment, 2026-12-15).
   - **Document text is not masked before Gemini.** Pages are read by Gemini before our
     privacy layers, and the same text is later embedded (0017) and used for answers (0020).
     It is the tenant's own business content that the chatbot must be able to answer from.
   - **End-user chat messages are different:** they still go through the privacy layers
     before they reach Gemini for answers (0020). Only document text goes unmasked.
   - **No per-tenant opt-out for now.** Reading, embeddings and answers all use Google, so
     switching off Gemini reading alone would not keep a tenant's text away from Google; it
     would only make scans, tables and Hindi worse. A real opt-out would need a whole
     non-Google pipeline (local embeddings, another answer model): not planned.
   - **Tenants are told:** Google Cloud (Vertex AI) is listed as a **subprocessor** for
     reading documents, embeddings and answers, in our terms and data processing agreement
     (DPA). Google's data processing terms apply; paid Vertex AI does not use the data for
     training. The free Gemini API stays limited to public test documents (point 4).
   - **Region:** Vertex AI with in-region processing, for example Mumbai (`asia-south1`) for
     tenants in India and an EU region for EU tenants.
   - **Final wording** in the terms and DPA, and which tenants get which region: manager and
     legal.

## Open questions
1. **PyMuPDF licence** (AGPL): buy Artifex's commercial licence, or use pypdfium2 as the fast
   engine (free; with Gemini first its weaker reading matters less, it is only the first
   version and the backup).
2. **Region per tenant** (point 7): core must store each tenant's processing region (a tenant
   field) and pass it to the worker with every job, so the worker calls the matching Vertex
   endpoint for reading and embeddings (and chat-service for answers). Open item for Aarti:
   the tenant field, the contract change (`core.yaml`, `docs/contracts/celery-tasks.md`) and
   passing it to the worker; the worker side follows (B15/B16). Until then one region per
   deployment (`GOOGLE_CLOUD_LOCATION`).
3. **DOCX checking:** Gemini cannot read DOCX; converting DOCX to PDF first would need
   LibreOffice (new tool) - only if wanted later.
4. **Image size:** once Docling is only used for DOCX, its OCR models (EasyOCR) can leave the
   image (smaller, faster builds) - cleanup task after this decision.

## Consequences
- Scans, columns, tables and Hindi become usable for the chatbot; the worker needs ~560 MB
  instead of 3.2 GB, so several can run on small servers.
- A paid dependency on Google (Vertex AI) with a per-page cost; PyMuPDF and, optionally,
  Docling cover outages.
- Settings for production: `EXTRACTION_STRATEGY=rich_first`, `EXTRACTION_FAST_ENGINE=pymupdf`
  (or pypdfium2), `EXTRACTION_RICH_ENGINE=gemini`, `EXTRACTION_DOCX_ENGINE=docling`,
  `EXTRACTION_FALLBACK_OCR=none`, `GEMINI_USE_VERTEX=true`, `GEMINI_MIN_SECONDS_BETWEEN_CALLS=0`.
