# 0025 - Reading websites: files, links and crawl limits

- **Status:** Accepted (Kiran + Aarti, 2026-12-22)
- **Date:** 2026-12-22
- **Applies to:** ingestion worker (crawler, B14/B15), core-service (tenant settings), chat
  (answers), dashboard (Branding), widget
- **Builds on:** 0006 (crawler), 0015 (fast-first), 0018 (reading documents with Gemini),
  0019 (web pages to text, updated by this record), 0020 (retrieval), 0016 (roles)

## Context
Testing the deployed Pixelvyne website source showed three gaps:
1. **Files on the website are skipped.** The crawler reads only HTML pages; a PDF or Word
   file linked from a page (brochure, price list, policy) never reaches the knowledge.
2. **Links are lost.** 0019 keeps a link's words but not its address, and the chatbot does
   not know which page a passage comes from. Asked "Gib mir einen Link zu Procyra", it could
   only say "look on our website under Operations Vyne".
3. **Owners cannot set the crawl limits.** Core stores `crawl.max_pages` (1-1000) and
   `crawl.max_depth` (1-20) per tenant, but the dashboard has no field for them, and owners
   and admins could both change them through the API.

## Decision
1. **Files on the same website are read: PDF and DOCX.**
   - Found the same way as pages: links on pages of the same website, with the same section
     rules (0006) and within `max_depth`. A file is recognised by its Content-Type
     (`application/pdf`, the DOCX type), or by `.pdf` / `.docx` in the address when the
     server sends `application/octet-stream`; the first bytes must match (`%PDF`, ZIP).
   - Every file **counts as one page** toward `max_pages`. Links inside files are not
     followed.
   - **Only files on the same website** (same rule as pages): a PDF on another domain (a
     CDN, a partner site) is not read; the crawl report lists it as "outside the website".
   - **At most 20 MB per file** (`CRAWL_MAX_FILE_BYTES`).
   - **Pages read per file depend on the plan** (0021): a new limit
     `website_file_pages` in `USAGE_PLANS` - proposed free 20, starter 100, pro 300,
     enterprise 500 (never more than the document limit `EXTRACTION_MAX_PAGES`, 500); the
     manager sets the final numbers there. Core sends it to the worker with the crawl
     limits of the source; unknown plan = the free value. Longer files are read up to that
     page and the crawl report says so; owners who need a whole long document upload it as
     a document source (25 MB / 500 pages, as today).
   - Read with the same reader as uploaded documents: PyMuPDF first, Gemini for hard pages
     in the background (0015, 0018); DOCX with Docling. The passages' address is the
     **file's URL** and the page number.
   - Website files are public, so the free Gemini key's rule (public documents only) holds.
   - The crawl report lists files read, too big, unreadable or password-protected.
2. **Links are kept in the text (update of 0019, point 1).** Links in a page's main content
   are written as Markdown `[words](https://...)`: relative addresses made absolute, only
   `http`/`https` (no `javascript:`, `mailto:`, `tel:`), at most 300 characters per address.
   Menus, headers and footers stay removed, so their links do too.
3. **Answers can give links (chat).** Each passage sent to the AI model carries its
   address (page URL, or file URL and page). Answer rules:
   - give a link **only when the customer asks for one** or it is clearly the answer
     ("where can I download the brochure?");
   - only addresses that appear in the passages or as their address; **never invent or
     change one**;
   - privacy layer 6 still runs on the answer.
   The widget shows `http(s)` addresses in answers as clickable links (new tab,
   `noopener noreferrer`); other text stays plain. Sources stay hidden from visitors (B21).
4. **Crawl limits, set by the owner in the dashboard (Branding, "Website reading").**
   - `max_depth`: **2-10** link clicks from the source's address (default 10).
   - `max_pages`: **1-1000** pages and files per crawl (default 200).
   - Only the **owner** may change `crawl`; admins and others see the values. An admin's
     settings change that includes `crawl` is refused (403); without `crawl` it works as
     before.
   - Existing tenants are moved into the range once (depth 1 -> 2, above 10 -> 10).
   - The worker also keeps the values inside these limits, whatever it receives.
   - A changed limit applies to the next crawl ("Read website again").

## Consequences
- Contract first (`core.yaml`: `CrawlSettings` limits, owner-only `crawl`), then core,
  worker, chat and dashboard PRs.
- The worker's settings get `CRAWL_MAX_FILE_BYTES` (20 MB). Core's `USAGE_PLANS` gets
  `website_file_pages` per plan and passes it with the source's crawl limits (internal
  field, worker contract).
- Existing website sources get links and files only after "Read website again".
- A website with many PDFs costs more Gemini reading (about $1 per 1,000 difficult pages,
  0018); `max_pages` and the plan's `website_file_pages` bound it.
- Chunks become slightly longer where pages have many links.

## Answered in review (Aarti, 2026-12-22)
1. Files on other domains (CDN, partner sites): **not read**, same website only.
2. Pages per website file: **depend on the plan** (point 1, `website_file_pages`).

## Open questions
1. The final `website_file_pages` numbers per plan (manager, with 0021's plan numbers).
