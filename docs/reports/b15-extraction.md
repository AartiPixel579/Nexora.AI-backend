# B15 - Document extraction: evaluation and decision

- **Task:** B15 part 2 ("a short report with speed and quality numbers decides keep or switch")
- **Date:** 2026-12-14
- **Run by:** Kiran · **To be reviewed by:** Aarti
- **Decision:** PyMuPDF + **Gemini** for PDF, Docling only for DOCX: decision
  [0018](../decisions/0018-document-reading-engines.md)

## 1. What was compared
| Setup | Fast engine | Rich engine |
|---|---|---|
| fast-pymupdf | PyMuPDF | - |
| fast-pypdfium2 | pypdfium2 | - |
| rich-docling | - | Docling (layout, tables, EasyOCR en + hi) for every page |
| hybrid-pymupdf / hybrid-pypdfium2 | PyMuPDF / pypdfium2 | Docling for difficult pages (not finished: Docling too slow, see 3.5) |
| **hybrid-gemini** | PyMuPDF | **Gemini `gemini-3.1-flash-lite`** for pages with tables, columns, little text, a page-sized scan picture under the text, or a complex script (Hindi) |
| gemini-first | PyMuPDF (backup and check) | Gemini for every page (to be run before production) |

DOCX can only be read by Docling, so DOCX is measured once, under rich-docling.

## 2. Documents
37 public, non-confidential documents, within the production limits (25 MB, 500 pages),
cut to at most 5 pages. The files are **not** in the repo; their sources are listed in
`b15-documents.csv`.

| Type | Count | Of which Hindi | With expected text |
|---|---|---|---|
| digital (simple text) | 13 | 5 | 7 |
| tables | 6 | - | 4 |
| columns (two or more) | 6 | - | 3 |
| scanned | 9 | 2 | 5 |
| docx | 3 | - | 3 |

Quality = word error rate (WER) against hand-written expected texts (0% = every word right),
for the 22 generated documents. The 15 real documents have no expected text: `compare.py`
shows each engine's text next to the others for a comparison with the original by eye
(done so far for the pages named in 3.3).

## 3. Results

### 3.1 Summary
| Setup | Documents ok | Errors | Median s/page | Documents/hour (1 worker) | Mean WER | Mean WER (hi) | Peak memory MB |
|---|---|---|---|---|---|---|---|
| fast-pymupdf | 27 | 7 | 0.037 | 23541 | 22.2% | 49.0% | 74 |
| fast-pypdfium2 | 27 | 7 | 0.056 | 21044 | 52.2% | 130.5% | 80 |
| rich-docling | 22 | 2 | 4.510 | 35 | 23.3% | 66.8% | 3214 |
| **hybrid-gemini** | **34** | **0** | 1.321 | 577 | **0.0%** | **0.0%** | 567 |

Errors of the fast engines = scans (no text layer). Docling's 2 errors = scans it could not
read at all.

### 3.2 By document type
| Mean WER | fast-pymupdf | fast-pypdfium2 | rich-docling | hybrid-gemini |
|---|---|---|---|---|
| columns | 54.7% | 79.3% | 0.0% | 0.0% |
| digital | 21.0% | 55.9% | 35.9% | 0.0% |
| docx | - | - | 0.0% | - |
| scanned | - | - | 71.8% | 0.0% |
| tables | 0.0% | 25.1% | 0.0% | 0.0% |

| Median s/page | fast-pymupdf | fast-pypdfium2 | rich-docling | hybrid-gemini |
|---|---|---|---|---|
| columns | 0.067 | 0.065 | 2.244 | 2.232 |
| digital | 0.034 | 0.048 | 1.869 | 0.094 |
| scanned | 0.033 | 0.064 | **243.803** | 1.554 |
| tables | 0.032 | 0.053 | 5.251 | 2.039 |

Gemini times are the answering call only; free-tier pauses are counted separately (141 s in
total for the run). The "digital" error rates of PyMuPDF, pypdfium2 and Docling come from the
Hindi documents; English text pages were 0% with every engine.

### 3.3 File by file: scans and Hindi
| Document | Expected text | fast-pymupdf | rich-docling | hybrid-gemini |
|---|---|---|---|---|
| gen-scan-en-01 | yes | failed | 66% | **0%** |
| gen-scan-en-02 | yes | failed | failed | **0%** |
| gen-scan-en-03 | yes | failed | failed | **0%** |
| gen-scan-hi-04 | yes | failed | 72% | **0%** |
| gen-scan-hi-05 | yes | failed | 78% | **0%** |
| gen-hindi-01 / 02 / 03 | yes | 52% / 51% / 44% | 88% / 87% / 76% | **0% / 0% / 0%** |
| real-policy-01 / 02 | no | failed | read / not run | read |
| real-scan-01 | no | hidden OCR layer | not run | Gemini; differs from the hidden OCR layer on all 5 pages (_by eye: which matches the original?_) |
| real-scan-02 | no | hidden OCR layer | not run | Gemini; agrees with the hidden OCR layer |

Checked by eye: the three-column page of the HP user guide (PyMuPDF mixes the columns line
by line, Gemini keeps each column together with its heading); the cover page text ("HP
DeskJet 2800e …", only in a picture) after the prompt fix in 3.5.

### 3.4 Gemini: tokens, cost and checks
| Pages sent to Gemini | Input tokens/page | Output tokens/page | Cost per 1,000 Gemini pages | Cost per 1,000 pages uploaded | Flagged pages | Backup pages |
|---|---|---|---|---|---|---|
| 82 | 596 | 594 | $1.04 | $0.89 | 6 | 0 |

Prices: $0.25 input / $1.50 output per 1M tokens (gemini-3.1-flash-lite, paid tier, December
2026). Flagged: real-scan-01 (all pages `text_layer_differs`: the scanner's hidden OCR layer
disagrees with Gemini) and the HP guide's cover (`empty`, fixed in 3.5).

### 3.5 What the runs taught us (all fixed in the code)
- **Free tier overload:** calls with 5 heavy pages got `503` or timed out; single pages
  worked. The engine now splits such calls down to single pages, retries timeouts, waits as
  long as Gemini asks, and logs every retry.
- **Empty answers:** once, Gemini returned nothing for a scanned policy (the next run read it
  fine). The reason is now logged and flagged (`stopped_recitation`, `stopped_safety`, ...);
  a page with a text layer then keeps PyMuPDF's text.
- **Scans with a hidden OCR layer** (made by the scanner) looked like digital pages and
  skipped Gemini. Pages ≥ 80% covered by a picture now go to Gemini (`scanned_text_layer`).
- **Hindi text pages** went to PyMuPDF (49% errors). Pages mostly in complex scripts (Indic,
  Arabic, Hebrew, Thai, ...) now go to Gemini (`EXTRACTION_COMPLEX_SCRIPTS_TO_RICH`).
- **Cover text in pictures** was answered with `[no text]`. The prompt now asks for every
  visible word, including covers, banners, logos and diagrams.
- **Docling** could not finish its hybrid runs on the laptop: 600 s timeouts on 5-page scans,
  and the 8 GB laptop froze whenever Docling ran.

### Hardware
Laptop: 8 GB RAM, Docker Desktop with WSL limited to 4 GB and 2 CPUs; one job at a time, CPU
only. Gemini runs at Google, so its speed does not depend on the worker's CPU.

## 4. Licences and cost
| Library / service | Licence / terms | Cost for production |
|---|---|---|
| PyMuPDF | AGPL-3.0 or commercial (Artifex) | Commercial licence for our closed SaaS (price on request), or pypdfium2 |
| pypdfium2 / PDFium | Apache-2.0 / BSD-3 | Free |
| Docling | MIT (models: their model cards) | Free; only for DOCX now |
| Gemini (Vertex AI) | Google Cloud terms + data processing agreement | ~$1.04 per 1,000 pages Gemini reads. Per 1,000 uploaded pages: hybrid ~$0.89 (measured), Gemini first ~$1.04 (every page). Example: 100,000 pages a month = ~$90-105 |

Free tier for development only: public test documents, Google may use the data.

**Questions for the manager:** (1) the Google Cloud account, budget and regions for Vertex AI;
(2) the PyMuPDF licence: buy it, or use pypdfium2 (with Gemini first it is only the first
version and the backup); (3) how the Gemini cost is passed on (page quota per plan).

## 5. Decision
See [0018](../decisions/0018-document-reading-engines.md).
- **Strategy:** Gemini first (`rich_first`), as the team wants; `hybrid` (measured above, half
  the Gemini cost) stays available. A gemini-first evaluation run confirms it before
  production.
- **Engines:** PyMuPDF (fast, first version, backup and check), Gemini (all PDF pages),
  Docling (DOCX; optional backup OCR).
- **Worker sizing:** ~560 MB per worker instead of 3.2 GB; one Gemini call takes ~2-3 s per
  page, so throughput is set by Vertex AI quotas, not by the server.
- **Settings:** `EXTRACTION_STRATEGY=rich_first`, `EXTRACTION_RICH_ENGINE=gemini`,
  `EXTRACTION_DOCX_ENGINE=docling`, `EXTRACTION_FALLBACK_OCR=none`, `GEMINI_USE_VERTEX=true`.

## 6. How to repeat
See "Evaluate the extraction (B15 part 2)" in `services/ingestion_worker/README.md`:
`evaluate.py` for the numbers, `compare.py` for expected vs extracted, file by file.
