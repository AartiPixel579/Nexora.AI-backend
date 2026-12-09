# B15 - Document extraction: evaluation and decision

- **Task:** B15 part 2 ("a short report with speed and quality numbers decides keep or switch")
- **Date:** _(fill in)_
- **Run by:** Kiran · **Reviewed by:** Aarti
- **Decision:** _(fill in after the run: see section 5)_

## 1. What was compared
| Setup | Fast engine | Rich engine |
|---|---|---|
| fast-pymupdf | PyMuPDF | - |
| fast-pypdfium2 | pypdfium2 | - |
| rich-docling | - | Docling (layout, tables, OCR en + hi) |
| hybrid-pymupdf | PyMuPDF | Docling for pages with tables, columns or little text |
| hybrid-pypdfium2 | pypdfium2 | Docling for pages with columns or little text (no table detection) |

DOCX can only be read by Docling, so DOCX is measured once, under rich-docling.

## 2. Documents
_(N)_ public, non-confidential documents, within the production limits (25 MB, 500 pages).
The files are **not** in the repo; their sources are listed in `b15-documents.csv`.

| Type | Count | Of which Hindi |
|---|---|---|
| digital (simple text) | | |
| tables | | |
| columns (two or more) | | |
| scanned | | |
| docx | | |

Quality was measured on _(n)_ documents with a hand-written reference text (word error rate,
WER; 0% = perfect) and scored by hand (1-5) for tables and reading order.

## 3. Results
_(paste results/summary.md here)_

### Manual scores (1-5, mean)
| Setup | Tables | Reading order |
|---|---|---|
| | | |

### Hardware
_(laptop CPU, RAM given to Docker; worker runs one job at a time, CPU only)_

## 4. Licences and cost
| Library | Licence | Cost for production |
|---|---|---|
| PyMuPDF | AGPL-3.0 or commercial (Artifex) | Commercial licence needed for our closed SaaS |
| pypdfium2 / PDFium | Apache-2.0 / BSD-3 | Free |
| Docling | MIT (models: check their model cards) | Free; hosted Docling Serve possible later |

**Question for the manager:** _(e.g. "PyMuPDF is X% better than pypdfium2 on Y, is that
worth the licence?" - fill in from the numbers)_

## 5. Decision
- **Strategy:** keep hybrid / switch to _(…)_, because _(numbers)_
- **Fast engine:** PyMuPDF / pypdfium2, because _(numbers + licence)_
- **Worker sizing:** _(documents per hour with one job at a time, peak memory: is concurrency 1
  enough, or does Docling need its own worker?)_
- **Settings to change:** `EXTRACTION_STRATEGY=…`, `EXTRACTION_FAST_ENGINE=…`

## 6. How to repeat
See "Evaluate the extraction (B15 part 2)" in `services/ingestion_worker/README.md`.
