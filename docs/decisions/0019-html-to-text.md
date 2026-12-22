# 0019 - Web pages to text (B14 follow-up, before B16 stores website chunks)

- **Status:** Accepted (Kiran + Aarti, 2026-12-15), with the conditions below
- **Date:** 2026-12-15
- **Applies to:** ingestion worker, between the crawl (B14, 0006) and chunking (B16, 0017)
- **Builds on:** 0006 (crawler, amended 2026-12-15), 0017 (chunks get Markdown headings)

## Context
The crawler keeps the raw HTML of every page. Nothing turns it into text yet, so menus,
headers, footers, cookie banners and "next page" bars would end up in every chunk, and the bot
would answer from them. PDFs and DOCX have their reader (B15, 0018); web pages need one too.
It must keep the main text, headings (B16 cuts chunks by section), code blocks and tables, and
work on any client's website, in any language.

## Test
Pages from manual crawls with `ingestion/crawl_cli.py` (public sites only, kept outside the
repo): the Python tutorial in English and French and react.dev/learn (45 article pages), and
gov.uk/browse/driving (15 hub pages with link lists). Yardstick: the text of the part each site
marks as its main content (`role="main"`, `<article>`, `<main>`). Measured: how much of it
each method keeps (recall), how much of its output belongs to it (clean), code blocks and
headings kept, time per page. The tools were run in a separate workspace, not in the project.

| Method | Articles: kept / clean | Worst article | Hub pages: kept / clean | Code | Headings | ms/page |
|---|---|---|---|---|---|---|
| All visible text (no cleaning, today) | 100% / **82%** | 99% | 100% / **33%** | 100% | 100% | 2 |
| trafilatura | 94% / 100% | **34%** (link-list page) | **20%** / 43% | 95% | 98% | 20-27 |
| readability-lxml + markdownify | 84% / 99% | **4%** | 10% / 100% | 80% | 84% | 36 |
| Own rules (lxml) + markdownify | 99% / 99% | 94% | 90% / 100% | 96% | 100% | 6-34 |

- Without cleaning, 18% (docs sites) to 67% (gov.uk) of the stored text is page frame.
- trafilatura is very clean on articles but drops link lists (tables of contents, hub pages).
- readability lost almost a whole page once: ruled out.
- Own rules score best, **but** they use the same `<main>`/`<article>` markers as the
  yardstick, so their score is flattering; they only work as well where a site marks its main
  content (most modern sites, WordPress, Shopify themes do; older sites often do not).
- Speed does not matter: tens of milliseconds per page against ~1.3 s to fetch it.

## Proposal
1. **Own rules first:** remove `script`, `style`, `noscript`, `template`, `svg`, `nav`,
   `header`, `footer`, `aside`, `form`, `button`, elements with ARIA roles navigation / banner /
   contentinfo / search, and `aria-hidden="true"`; then take the largest `<main>`, `<article>`
   or `role="main"` element and convert it to **Markdown** (headings, lists, tables, code
   blocks; links kept as text only - **changed by 0025:** links in the main content are
   kept as `[words](https://...)`, absolute `http`/`https` addresses only).
2. **trafilatura as the backup** for pages without such an element (Markdown output, tables
   on, links off), and when the own-rules text is very short.
3. **Pages with almost no text** after both (under ~50 words) are kept out of the chunks and
   counted in the crawl report, like the bot-protection pages (0006 amendment).
4. **Libraries:** lxml is already in the worker (through Scrapy/parsel). New:
   `markdownify` (MIT, depends on beautifulsoup4, MIT) and `trafilatura` (Apache 2.0, with a
   few small dependencies such as justext, htmldate, courlan). **Needs Aarti's OK.**
   Without them: own rules with our own small Markdown converter on lxml, and no backup.
5. **Gemini is not needed** here: web pages already contain their text. It stays an option
   for pages that are really hard (later, if real client sites show a need).
6. Tests with small fixed HTML pages; a manual check tool like `crawl_cli.py` that writes the
   Markdown next to each saved page.

## Conditions (Aarti, 2026-12-15)
1. Exact versions (`==`) in the worker's requirements, trafilatura's and markdownify's
   dependencies included.
2. trafilatura only extracts text from HTML Scrapy already downloaded; never its own URL
   fetching, so robots.txt, domain limits and the private-IP check stay in Scrapy only.
3. Tests with Hindi, Spanish, French and German pages, not only English.
4. Ingestion worker only (not core-service or platform-common).

Implemented in `services/ingestion_worker/ingestion/web_text.py` (`page_to_text`); the crawl
tool saves each page's clean text as `pages/NNN.md`.

## Open questions
1. Re-test on 2-3 real client-like websites (shop, company site) once a client agrees, before
   B16 stores website chunks in production.
2. Cookie banners that are plain `div`s are removed by their id/class (cookie, consent, gdpr,
   onetrust, didomi, usercentrics ...; small elements only): extend the list if real sites show
   banners in the chunks.

## Update 2026-12-22 (0025)
Links in the main content are now kept with their address, as Markdown `[words](url)`:
relative addresses made absolute, only `http`/`https`, at most 300 characters each. Menus,
headers and footers are still removed with their links. Reason: the chatbot could not give
a link when a visitor asked for one. Details and the answer rules: 0025.
