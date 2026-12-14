"""B15 evaluation: the same documents through every extraction setup (B15 - Kiran).

    python -m ingestion.extraction.evaluate local-documents [--setups ...] [--limit 3]
                                                            [--only a.pdf,b.pdf]

The folder holds the test documents (public, non-confidential, never committed) and:
- documents.csv   file,type,language,source_url   (type: digital|tables|columns|scanned|docx)
- <file>.reference.md   optional hand-written correct text (with <!-- page N --> markers it
                        may cover only some pages) -> word error rate
- scores.csv      created by this script: fill in 1-5 for tables and reading order

Results go to <folder>/results/: results.csv (one row per document and setup), summary.md,
and the extracted text of every run (<setup>/<file>.md) for the manual scores.
Every document's result is saved as soon as it is done (<setup>.jsonl). Running the same
command again continues where it stopped (after a crash or Ctrl+C); --fresh starts the
chosen setups from scratch. The summary covers every setup measured so far.
Each setup runs in its own process, so its peak memory can be measured; its engines are
loaded once and warmed up first, so Docling's start-up time is not counted per document.
Limits as in production: EXTRACTION_MAX_FILE_BYTES (25 MB) and EXTRACTION_MAX_PAGES (500).
Gemini setups (rich-gemini, hybrid-gemini) run only when named in --setups and need
GEMINI_API_KEY; on the free tier set GEMINI_MIN_SECONDS_BETWEEN_CALLS=7 and use only public
documents. The summary shows their tokens, estimated cost and the pages to check by hand.
No Django: runs with the worker's environment variables only.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ingestion.extraction.base import ExtractionError
from ingestion.extraction.engines import load_engine, options_from_environment
from ingestion.extraction.quality import word_error_rate
from ingestion.extraction.router import extract_document

# setup: (strategy, fast engine, rich engine). In "rich" setups the fast engine only counts
# the pages. DOCX is read by Docling and measured once, under rich-docling.
SETUPS = {
    "fast-pymupdf": ("fast", "pymupdf", None),
    "fast-pypdfium2": ("fast", "pypdfium2", None),
    "rich-docling": ("rich", "pypdfium2", "docling"),
    "hybrid-pymupdf": ("hybrid", "pymupdf", "docling"),
    "hybrid-pypdfium2": ("hybrid", "pypdfium2", "docling"),
    "rich-gemini": ("rich", "pypdfium2", "gemini"),
    "hybrid-gemini": ("hybrid", "pymupdf", "gemini"),
    "gemini-first": ("rich_first", "pymupdf", "gemini"),  # no backup OCR: Gemini's real result
}
DOCX_SETUP = "rich-docling"
FILE_TYPES = {".pdf": "pdf", ".docx": "docx"}
RESULT_FIELDS = [
    "file", "type", "language", "setup", "status", "error", "pages", "seconds",
    "seconds_per_page", "chars", "pages_per_engine", "wer",
    "ai_pages", "input_tokens", "output_tokens", "flagged_pages", "waited_seconds",
    "backup_pages",
]  # fmt: skip
# Gemini prices in USD per 1M tokens, for the cost estimate in the summary
# (gemini-3.1-flash-lite, paid tier, December 2026; set them if the model or price changes)
PRICE_INPUT_PER_M = float(os.environ.get("GEMINI_PRICE_INPUT_PER_M", "0.25"))
PRICE_OUTPUT_PER_M = float(os.environ.get("GEMINI_PRICE_OUTPUT_PER_M", "1.50"))
SCORE_TYPES = {"tables", "columns", "scanned"}


# --------------------------------------------------------------------------- documents
def read_documents(folder: Path) -> list[dict]:
    """The documents to test: documents.csv if present, otherwise every PDF/DOCX file."""
    manifest = folder / "documents.csv"
    if manifest.exists():
        with manifest.open(encoding="utf-8", newline="") as file:
            rows = [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(file)]
    else:
        rows = [
            {"file": p.name, "type": "", "language": "", "source_url": ""}
            for p in sorted(folder.iterdir())
            if p.suffix.lower() in FILE_TYPES
        ]
    documents = []
    for row in rows:
        path = folder / row["file"]
        if not path.exists():
            print(f"  ! {row['file']} is listed in documents.csv but missing", file=sys.stderr)
            continue
        file_type = FILE_TYPES.get(path.suffix.lower())
        if file_type is None:
            continue
        documents.append(
            {
                **row,
                "path": str(path),
                "file_type": file_type,
                "type": row.get("type") or file_type,
                "language": row.get("language") or "en",
            }
        )
    return documents


def check_limits(document: dict, max_bytes: int, max_pages: int) -> str | None:
    """Why a document is outside production limits, or None."""
    path = Path(document["path"])
    if path.stat().st_size > max_bytes:
        return f"larger than {max_bytes // (1024 * 1024)} MB"
    if document["file_type"] == "pdf":
        try:
            pages = load_engine("pypdfium2").page_count(path)
        except ExtractionError as exc:
            return str(exc)
        if pages > max_pages:
            return f"more than {max_pages} pages"
    return None


# --------------------------------------------------------------------------- one setup
def run_setup(setup: str, documents: list[dict], out: Path, options: dict, max_pages: int):
    """Runs in its own process: every document through one setup. Each result is appended to
    <setup>.jsonl right away; documents already in that file are skipped."""
    strategy, fast_name, rich_name = SETUPS[setup]
    log = out / f"{setup}.jsonl"
    # Documents that failed only because the reading service was busy are tried again
    done = {row["file"] for row in _read_jsonl(log) if not row.get("temporary")}
    todo = [d for d in documents if d["file"] not in done]
    if not todo:
        print(f"  {setup}: all documents already done")
        return
    if done:
        print(f"  {setup}: continuing, {len(done)} document(s) already done")
    fast = load_engine(fast_name, options)
    rich = load_engine(rich_name, options) if rich_name else fast
    if rich_name == "gemini":
        _warm_up("fast", fast, fast, max_pages)  # a warm-up call to Gemini would only cost
    else:
        _warm_up(strategy, fast, rich, max_pages)

    texts = out / setup
    texts.mkdir(parents=True, exist_ok=True)
    for document in todo:
        row = {k: document.get(k, "") for k in ("file", "type", "language")}
        row["setup"] = setup
        if document["file_type"] == "docx" and setup != DOCX_SETUP:
            continue  # only Docling reads DOCX: measured once, under rich-docling
        started = time.perf_counter()
        try:
            result = extract_document(
                Path(document["path"]),
                document["file_type"],
                strategy=strategy,
                fast=fast,
                rich=rich,
                max_pages=max_pages,
                # Gemini reads the page image: complex-script pages go there too
                complex_scripts_to_rich=rich_name == "gemini",
            )
        except ExtractionError as exc:
            temporary = "not available" in str(exc)  # busy service: try again next run
            _append(log, {**row, "status": "error", "error": str(exc), "temporary": temporary})
            again = " (tried again on the next run)" if temporary else ""
            print(f"  {setup:17} {document['file']}: error: {exc}{again}", flush=True)
            continue
        seconds = time.perf_counter() - started
        report = result.report()
        waited = 0.0
        if rich_name == "gemini":
            # Count reading time only: free-tier pauses and retries are not the engine's speed
            waited = max(0.0, seconds - report["seconds"])
            seconds = report["seconds"]
        (texts / f"{document['file']}.md").write_text(result.markdown, encoding="utf-8")
        result_row = {
            **row,
            "status": "ok",
            "pages": report["page_count"],
            "seconds": round(seconds, 3),
            "seconds_per_page": round(seconds / max(1, report["page_count"]), 3),
            "chars": report["chars"],
            "pages_per_engine": json.dumps(report["pages_per_engine"]),
            "wer": _wer(document, result.markdown),
            "ai_pages": sum(1 for p in result.pages if p.engine == "gemini"),
            "input_tokens": report["input_tokens"],
            "output_tokens": report["output_tokens"],
            "flagged_pages": report["flagged_pages"],
            "waited_seconds": round(waited, 1),
            # gemini-first: pages where PyMuPDF's text was used instead of Gemini's
            "backup_pages": sum(
                1 for p in result.pages if {"rich_failed", "kept_text_layer"} & set(p.flags)
            ),
        }
        flags = {p.number: p.flags for p in result.pages if p.flags}
        if flags:
            result_row["flags"] = json.dumps(flags)
        _append(log, result_row)
        note = f" (+{waited:.0f}s free-tier waiting)" if waited >= 1 else ""
        print(f"  {setup:17} {document['file']}: {result_row['seconds']}s{note}", flush=True)


def _append(log: Path, row: dict) -> None:
    """Save one result at once, with the process's peak memory so far (Linux: KB -> MB)."""
    peak_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    with log.open("a", encoding="utf-8") as file:
        file.write(json.dumps({**row, "peak_memory_mb": round(peak_mb)}) + "\n")


def _read_jsonl(path: Path) -> list[dict]:
    """The saved results; when a document was run again, only its latest result counts."""
    if not path.exists():
        return []
    latest: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:  # a line cut off by a crash: that document runs again
            continue
        latest.pop(row.get("file"), None)  # keep the order of the latest results
        latest[row.get("file")] = row
    return list(latest.values())


def _warm_up(strategy, fast, rich, max_pages) -> None:
    """Load libraries and models before timing anything (Docling loads its models on first
    use; the PDF libraries also do some set-up on their first page)."""
    import pymupdf  # only to make a one-page PDF

    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / "warm-up.pdf"
        document = pymupdf.open()
        document.new_page().insert_text((72, 72), "Warm-up page", fontsize=14)
        document.save(path)
        try:
            extract_document(path, "pdf", strategy=strategy, fast=fast, rich=rich, max_pages=5)
        except ExtractionError:
            pass


def _wer(document: dict, markdown: str) -> str:
    reference = Path(document["path"] + ".reference.md")
    if not reference.exists():
        reference = Path(document["path"]).with_suffix(".reference.md")
    if not reference.exists():
        return ""
    try:
        return f"{word_error_rate(markdown, reference.read_text(encoding='utf-8')):.4f}"
    except ValueError as exc:
        print(f"  ! WER of {document['file']}: {exc}", file=sys.stderr)
        return ""


# --------------------------------------------------------------------------- summary
def summarise(rows: list[dict], peak_memory: dict[str, int]) -> str:
    setups = [s for s in SETUPS if any(r["setup"] == s for r in rows)]
    lines = [
        "# B15 extraction evaluation - results",
        "",
        "| Setup | Documents ok | Errors | Median s/page | Documents/hour (1 worker) "
        "| Mean WER | Mean WER (hi) | Peak memory MB |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for setup in setups:
        mine = [r for r in rows if r["setup"] == setup]
        ok = [r for r in mine if r["status"] == "ok"]
        per_doc = [float(r["seconds"]) for r in ok]
        lines.append(
            f"| {setup} | {len(ok)} | {len(mine) - len(ok)} "
            f"| {_median(r['seconds_per_page'] for r in ok)} "
            f"| {round(3600 / statistics.mean(per_doc)) if per_doc else '-'} "
            f"| {_mean_wer(ok)} | {_mean_wer(r for r in ok if r['language'] == 'hi')} "
            f"| {peak_memory.get(setup, '-')} |"
        )

    types = sorted({r["type"] for r in rows})
    lines += ["", "## Mean WER by document type", ""]
    lines += ["| Type | " + " | ".join(setups) + " |", "|---" * (len(setups) + 1) + "|"]
    for kind in types:
        cells = [
            _mean_wer(
                r for r in rows if r["type"] == kind and r["setup"] == s and r["status"] == "ok"
            )
            for s in setups
        ]
        lines.append(f"| {kind} | " + " | ".join(cells) + " |")

    lines += ["", "## Median seconds per page by document type", ""]
    lines += ["| Type | " + " | ".join(setups) + " |", "|---" * (len(setups) + 1) + "|"]
    for kind in types:
        cells = [
            _median(
                r["seconds_per_page"]
                for r in rows
                if r["type"] == kind and r["setup"] == s and r["status"] == "ok"
            )
            for s in setups
        ]
        lines.append(f"| {kind} | " + " | ".join(cells) + " |")

    lines += _ai_usage(rows, setups)

    errors = [r for r in rows if r["status"] != "ok"]
    if errors:
        lines += ["", "## Errors and skipped documents", ""]
        lines += [f"- {r['file']} ({r['setup']}): {r['error']}" for r in errors]
    return "\n".join(lines) + "\n"


def _ai_usage(rows: list[dict], setups: list[str]) -> list[str]:
    """Tokens, estimated cost and flagged pages of the setups that use a paid AI engine."""
    ai_setups = [s for s in setups if SETUPS[s][2] == "gemini"]
    if not ai_setups:
        return []
    lines = [
        "",
        "## AI engine (Gemini): tokens, cost and checks",
        "",
        f"Prices used: ${PRICE_INPUT_PER_M} input / ${PRICE_OUTPUT_PER_M} output per 1M tokens "
        "(GEMINI_PRICE_INPUT_PER_M / GEMINI_PRICE_OUTPUT_PER_M). Free tier: $0.",
        "",
        "| Setup | Pages sent to Gemini | Input tokens/page | Output tokens/page "
        "| Cost per 1,000 Gemini pages | Cost per 1,000 pages uploaded | Flagged pages "
        "| Free-tier waiting | Backup pages |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for setup in ai_setups:
        ok = [r for r in rows if r["setup"] == setup and r["status"] == "ok"]
        ai_pages = sum(int(r.get("ai_pages") or 0) for r in ok)
        all_pages = sum(int(r.get("pages") or 0) for r in ok)
        tokens_in = sum(int(r.get("input_tokens") or 0) for r in ok)
        tokens_out = sum(int(r.get("output_tokens") or 0) for r in ok)
        cost = tokens_in / 1e6 * PRICE_INPUT_PER_M + tokens_out / 1e6 * PRICE_OUTPUT_PER_M
        flagged = sum(int(r.get("flagged_pages") or 0) for r in ok)
        waited = f"{sum(float(r.get('waited_seconds') or 0) for r in ok):.0f}s"
        backup = sum(int(r.get("backup_pages") or 0) for r in ok)
        if not ai_pages:
            lines.append(f"| {setup} | 0 | - | - | - | - | {flagged} | {waited} | {backup} |")
            continue
        lines.append(
            f"| {setup} | {ai_pages} | {round(tokens_in / ai_pages)} "
            f"| {round(tokens_out / ai_pages)} | ${cost / ai_pages * 1000:.2f} "
            f"| ${cost / max(1, all_pages) * 1000:.2f} | {flagged} | {waited} | {backup} |"
        )
    flagged_rows = [r for r in rows if r["setup"] in ai_setups and r.get("flags")]
    if flagged_rows:
        lines += ["", "Flagged pages (check these by hand):", ""]
        lines += [f"- {r['file']} ({r['setup']}): {r['flags']}" for r in flagged_rows]
    return lines


def _median(values) -> str:
    numbers = [float(v) for v in values if v not in ("", None)]
    return f"{statistics.median(numbers):.3f}" if numbers else "-"


def _mean_wer(rows) -> str:
    numbers = [float(r["wer"]) for r in rows if r.get("wer")]
    return f"{statistics.mean(numbers):.1%}" if numbers else "-"


def write_score_sheet(folder: Path, documents: list[dict], setups: list[str]) -> None:
    """Empty 1-5 scores for tables and reading order (only created once, never overwritten)."""
    sheet = folder / "scores.csv"
    if sheet.exists():
        return
    with sheet.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["file", "setup", "tables_1_to_5", "reading_order_1_to_5", "notes"])
        for document in documents:
            if document["type"] in SCORE_TYPES:
                for setup in setups:
                    writer.writerow([document["file"], setup, "", "", ""])


# --------------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare the extraction setups (B15).")
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--setups",
        default=",".join(s for s in SETUPS if SETUPS[s][2] != "gemini"),
        help="comma-separated; the Gemini setups (rich-gemini, hybrid-gemini) only when named",
    )
    parser.add_argument("--limit", type=int, default=0, help="only the first N documents")
    parser.add_argument("--only", default="", help="comma-separated file names to test")
    parser.add_argument("--fresh", action="store_true", help="start the chosen setups again")
    parser.add_argument("--run-setup", help=argparse.SUPPRESS)  # used for the child processes
    args = parser.parse_args(argv)

    folder = args.folder.resolve()
    out = folder / "results"
    options = options_from_environment()
    max_bytes = int(os.environ.get("EXTRACTION_MAX_FILE_BYTES", "26214400"))
    max_pages = int(os.environ.get("EXTRACTION_MAX_PAGES", "500"))

    documents = read_documents(folder)
    if args.only:
        wanted = {name.strip() for name in args.only.split(",") if name.strip()}
        missing = sorted(wanted - {d["file"] for d in documents})
        if missing:
            parser.error(f"--only: not found in {folder}: {missing}")
        documents = [d for d in documents if d["file"] in wanted]
    if args.limit:
        documents = documents[: args.limit]

    if args.run_setup:  # child process
        allowed = json.loads((out / "documents.json").read_text(encoding="utf-8"))
        logging.basicConfig(level=logging.WARNING, format="    %(message)s")
        run_setup(args.run_setup, allowed, out, options, max_pages)
        return 0

    setups = [s.strip() for s in args.setups.split(",") if s.strip()]
    unknown = [s for s in setups if s not in SETUPS]
    if unknown:
        parser.error(f"unknown setups {unknown}; known: {list(SETUPS)}")
    if not documents:
        parser.error(f"no PDF or DOCX files found in {folder}")

    out.mkdir(parents=True, exist_ok=True)
    rows, allowed = [], []
    for document in documents:
        reason = check_limits(document, max_bytes, max_pages)
        if reason:
            for setup in setups:
                rows.append(
                    {"file": document["file"], "type": document["type"],
                     "language": document["language"], "setup": setup,
                     "status": "skipped", "error": reason}
                )  # fmt: skip
        else:
            allowed.append(document)
    (out / "documents.json").write_text(json.dumps(allowed), encoding="utf-8")

    print(f"{len(allowed)} document(s), setups: {', '.join(setups)}")
    for setup in setups:
        if args.fresh:
            (out / f"{setup}.jsonl").unlink(missing_ok=True)
        print(f"- {setup}", flush=True)
        command = [sys.executable, "-m", "ingestion.extraction.evaluate", str(folder),
                   "--run-setup", setup, "--limit", str(args.limit)]  # fmt: skip
        package_root = Path(__file__).resolve().parents[2]  # so "-m ingestion..." is found
        if subprocess.run(command, cwd=package_root, check=False).returncode != 0:
            print(f"  ! setup {setup} stopped; run the same command again to continue")

    # Every setup measured so far, for the documents in this run
    names = {d["file"] for d in allowed}
    peak_memory = {}
    for setup in SETUPS:
        for row in _read_jsonl(out / f"{setup}.jsonl"):
            if row["file"] in names:
                peak = row.pop("peak_memory_mb", 0)
                peak_memory[setup] = max(peak_memory.get(setup, 0), peak)
                rows.append(row)

    with (out / "results.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=RESULT_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    (out / "summary.md").write_text(summarise(rows, peak_memory), encoding="utf-8")
    write_score_sheet(folder, allowed, setups)
    print(f"\nDone: {out / 'summary.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
