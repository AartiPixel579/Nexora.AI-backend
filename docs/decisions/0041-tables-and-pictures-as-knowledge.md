# 0041: Tables and pictures as knowledge; pictures in answers

- **Status:** Accepted (Aarti, 2026-12-29). Kiran reviews the worker and chat parts.
- **Why:** Companies keep price lists and timetables in Excel or CSV, and have menus, maps,
  floor plans, brochures and product photos as pictures. Aarti: "we can upload csv xlsx png
  everything and it can analyse and read and for photo if someone ask for photo so it
  analyse and provide it to user ... with relatable terms".

## Decision

1. **New upload types** (core, `knowledge/storage.py`): CSV (`text/csv`), Excel
   (`.xlsx`), PNG, JPEG and WebP, next to PDF and Word. The first bytes must match the type
   (CSV: text without NUL bytes; WebP: `RIFF....WEBP`). Pictures at most **10 MB**
   (`KNOWLEDGE_MAX_IMAGE_BYTES`; they go to the AI reader in one piece), the rest 25 MB.
2. **Tables** (worker, `extraction/table_engine.py`): no AI call. Every row becomes one
   line that names its columns, `Row 2: Plan: Basic | Price: 499 | Users: 5`, so each line
   is found and understood on its own, also when the chunker splits a long sheet. Excel:
   every visible sheet (`## Sheet: Prices`), the values Excel last calculated, read-only
   streaming; at most 200,000 cells. CSV: Python's own reader, `;` `\t` `|` recognised,
   UTF-8 or Windows-1252. **openpyxl** is pinned in the worker (approved by Aarti; Docling
   already depends on it).
3. **Pictures** (worker, `extraction/gemini_engine.py`): **always Gemini**, whatever
   `EXTRACTION_RICH_ENGINE` is (only it can say what a photo shows). One call per picture
   writes: what the picture is, what it shows, 5-15 **search words** (English and the
   language of the picture's text) and every word in it. People are never identified.
   Without `GEMINI_API_KEY` a picture fails to read; other files are not affected.
4. **Showing a picture** (chat): chat asks core which sources are pictures
   (`GET /internal/v1/knowledge-images`). Their passages are marked
   `Picture: <name>` for the answer model, which adds `[[PICTURE:n]]` when the visitor
   asks to see a picture, photo, menu, map, brochure ... in any language and wording, **or
   when the picture is the best match** (Aarti's choice). chat removes the mark and stores
   up to 2 pictures in the answer's new `images` (`[{knowledge_source_id, name}]`; chat
   migration 0005). A mark for a passage that is not a picture is ignored. Core down:
   the answer comes without a picture.
5. **The link** (`GET /v1/chat/conversations/{id}/images/{source_id}`, same readers as the
   messages): only for a picture this conversation was shown, so the widget cannot fetch
   other pictures by guessing ids. chat asks core
   (`GET /internal/v1/knowledge-images/{id}/url`) for a link to the active version,
   signed for the browser for 1 hour (`KNOWLEDGE_IMAGE_URL_SECONDS`), `inline` (PNG, JPEG
   and WebP only: no script can run in an `<img>`).
6. **Frontend:** Knowledge accepts the new files; the widget and the dashboard's
   conversation view show the pictures under the answer, with "Open" (full size).

## Consequences
- Tenant isolation: the new core endpoints run with the token's tenant under RLS; the
  chat endpoint checks the conversation token or the dashboard permission first.
- Gemini cost: one small call per picture when it is read (not per chat question).
- Not now: GIF/SVG/HEIC, old `.xls` files, pictures inside PDF/Word shown on their own,
  thumbnails in the Knowledge list.
