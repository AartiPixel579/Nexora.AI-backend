"""Compare the extracted text with the expected text, document by document (B15 - Kiran).

    python -m ingestion.extraction.compare local-documents [--type scanned] [--setups a,b]

Reads what evaluate.py saved (results/<setup>.jsonl and results/<setup>/<file>.md) and the
expected texts (<file>.reference.md next to the documents), and writes
results/compare-<type>.html: per document a table of the setups (engines used per page,
word error rate, status) and the expected and extracted text side by side, differences
highlighted. Documents without a reference text show the extracted texts side by side.

Plain Python, no other libraries: it also runs on Windows without Docker. The console gets
the same table as Markdown.
"""

from __future__ import annotations

import argparse
import csv
import difflib
import html
import json
import sys
from pathlib import Path

from ingestion.extraction.quality import word_error_rate

STYLE = """
body { font-family: system-ui, sans-serif; margin: 24px; color: #1f2328; }
h1 { font-size: 22px; } h2 { font-size: 18px; margin-top: 36px; border-top: 1px solid #d0d7de;
padding-top: 16px; } h3 { font-size: 15px; margin: 18px 0 6px; }
table.summary { border-collapse: collapse; margin: 8px 0 16px; }
table.summary th, table.summary td { border: 1px solid #d0d7de; padding: 4px 8px;
  font-size: 13px; text-align: left; vertical-align: top; }
table.summary th { background: #f6f8fa; }
.good { background: #dafbe1; } .bad { background: #ffebe9; } .mid { background: #fff8c5; }
table.diff { font-family: ui-monospace, monospace; font-size: 12px; border-collapse: collapse;
  width: 100%; table-layout: fixed; }
table.diff th { background: #f6f8fa; text-align: left; padding: 4px 6px; font-size: 13px;
  border: 1px solid #d0d7de; }
table.diff td { padding: 2px 6px; vertical-align: top; white-space: pre-wrap;
  overflow-wrap: anywhere; border-left: 1px solid #d0d7de; border-right: 1px solid #d0d7de; }
tr.same td { color: #1f2328; } tr.missing td.left, tr.changed td.left { background: #ffebe9; }
tr.extra td.right, tr.changed td.right { background: #dafbe1; }
del { background: #ff818266; text-decoration: none; }
ins { background: #4ac26b66; text-decoration: none; }
details { margin: 4px 0 12px; } summary { cursor: pointer; color: #0969da; font-size: 13px; }
.side { display: grid; gap: 12px; }
.side pre { background: #f6f8fa; padding: 8px; font-size: 12px; white-space: pre-wrap;
  max-height: 420px; overflow: auto; margin: 0; }
.note { color: #57606a; font-size: 13px; }
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--type", default="scanned", help="document type from documents.csv")
    parser.add_argument("--setups", default="", help="comma-separated (default: all measured)")
    args = parser.parse_args(argv)

    folder: Path = args.folder
    out = folder / "results"
    documents = [d for d in _documents(folder) if d["type"] == args.type]
    if not documents:
        print(f"No documents of type {args.type!r} in documents.csv", file=sys.stderr)
        return 1
    setups = [s for s in args.setups.split(",") if s] or sorted(p.stem for p in out.glob("*.jsonl"))
    results = {setup: _latest(out / f"{setup}.jsonl") for setup in setups}

    rows = [_compare(folder, out, document, setups, results) for document in documents]
    page = out / f"compare-{args.type}.html"
    page.write_text(_html(args.type, setups, rows), encoding="utf-8")
    print(_markdown(setups, rows))
    print(f"\nSide by side: {page}")
    return 0


# ---------------------------------------------------------------------- data
def _documents(folder: Path) -> list[dict]:
    manifest = folder / "documents.csv"
    if not manifest.exists():
        return []
    with manifest.open(encoding="utf-8", newline="") as file:
        return [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(file)]


def _latest(log: Path) -> dict[str, dict]:
    """{file: its latest saved result} of one setup."""
    latest: dict[str, dict] = {}
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            latest[row.get("file", "")] = row
    return latest


def _reference(folder: Path, name: str) -> str | None:
    for candidate in (
        folder / f"{name}.reference.md",
        (folder / name).with_suffix(".reference.md"),
    ):
        if candidate.exists():
            return candidate.read_text(encoding="utf-8")
    return None


def _compare(folder, out, document, setups, results) -> dict:
    name = document["file"]
    expected = _reference(folder, name)
    cells = {}
    for setup in setups:
        row = results[setup].get(name)
        text_file = out / setup / f"{name}.md"
        text = text_file.read_text(encoding="utf-8") if text_file.exists() else None
        cell = {"status": "not run", "engines": "", "wer": None, "text": text, "flags": ""}
        if row:
            cell["status"] = row.get("status", "")
            cell["error"] = row.get("error", "")
            cell["engines"] = _engines(row.get("pages_per_engine"))
            cell["flags"] = row.get("flags", "")
        if row and row.get("status") == "ok" and text is not None and expected is not None:
            cell["wer"] = word_error_rate(text, expected)
        cells[setup] = cell
    return {"document": document, "expected": expected, "cells": cells}


def _engines(value) -> str:
    try:
        counts = json.loads(value) if isinstance(value, str) else (value or {})
    except ValueError:
        return ""
    return ", ".join(f"{engine} {count}p" for engine, count in counts.items())


# ---------------------------------------------------------------------- output
def _verdict(cell: dict) -> str:
    if cell["status"] != "ok":
        return cell["status"] if cell["status"] == "not run" else "failed"
    if cell["wer"] is None:
        return "ok (no reference)"
    return f"{cell['wer']:.0%} errors"


def _markdown(setups: list[str], rows: list[dict]) -> str:
    lines = [
        "| Document | Expected text | " + " | ".join(setups) + " |",
        "|---|---|" + "---|" * len(setups),
    ]
    for row in rows:
        expected = "yes" if row["expected"] is not None else "no reference"
        cells = []
        for setup in setups:
            cell = row["cells"][setup]
            engines = f" ({cell['engines']})" if cell["engines"] else ""
            cells.append(_verdict(cell) + engines)
        lines.append(f"| {row['document']['file']} | {expected} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _css_class(cell: dict) -> str:
    if cell["status"] != "ok":
        return "bad"
    if cell["wer"] is None:
        return ""
    return "good" if cell["wer"] <= 0.05 else "mid" if cell["wer"] <= 0.25 else "bad"


def _html(doc_type: str, setups: list[str], rows: list[dict]) -> str:
    e = html.escape
    parts = [
        "<!DOCTYPE html><html><head><meta charset='utf-8'>",
        f"<title>B15 comparison: {e(doc_type)} documents</title><style>{STYLE}</style></head>",
        f"<body><h1>B15 extraction: {e(doc_type)} documents, expected vs extracted</h1>",
        "<p class='note'>Errors = word error rate against the hand-written expected text "
        "(0% = every word right). Green up to 5%, yellow up to 25%, red above or failed. "
        "Side by side: left the expected text, right the extracted text; "
        "<del>red</del> = expected but missing or different, <ins>green</ins> = extracted "
        "instead or extra.</p>",
        "<table class='summary'><tr><th>Document</th><th>Language</th>",
    ]
    parts += [f"<th>{e(s)}</th>" for s in setups] + ["</tr>"]
    for row in rows:
        doc = row["document"]
        parts.append(
            f"<tr><td><a href='#{e(doc['file'])}'>{e(doc['file'])}</a></td>"
            f"<td>{e(doc.get('language', ''))}</td>"
        )
        for setup in setups:
            cell = row["cells"][setup]
            engines = (
                f"<br><span class='note'>{e(cell['engines'])}</span>" if cell["engines"] else ""
            )
            parts.append(f"<td class='{_css_class(cell)}'>{e(_verdict(cell))}{engines}</td>")
        parts.append("</tr>")
    parts.append("</table>")

    for row in rows:
        doc = row["document"]
        parts.append(f"<h2 id='{e(doc['file'])}'>{e(doc['file'])}</h2>")
        parts.append(
            f"<p class='note'>Original: <a href='../{e(doc['file'])}'>{e(doc['file'])}</a>"
            f" &middot; language {e(doc.get('language', ''))}</p>"
        )
        texts = {s: c for s, c in row["cells"].items() if c["text"] is not None}
        failed = {s: c for s, c in row["cells"].items() if c["status"] not in ("ok", "not run")}
        for setup, cell in failed.items():
            parts.append(f"<p class='note'>{e(setup)}: failed: {e(cell.get('error', ''))}</p>")
        if row["expected"] is not None:
            for setup, cell in texts.items():
                flags = f" &middot; flags {e(cell['flags'])}" if cell["flags"] else ""
                parts.append(
                    f"<h3>{e(setup)}: {e(_verdict(cell))} ({e(cell['engines'])}){flags}</h3>"
                )
                table, identical = _diff_table(row["expected"], cell["text"], setup)
                if identical:
                    parts.append(
                        "<details><summary>Identical to the expected text, word for word "
                        "(show)</summary>" + table + "</details>"
                    )
                else:
                    parts.append(table)
        elif texts:
            parts.append(
                "<p class='note'>No expected text for this document: the extracted texts "
                "side by side (compare them with the original).</p>"
            )
            columns = f"repeat({len(texts)}, 1fr)"
            parts.append(f"<div class='side' style='grid-template-columns:{columns}'>")
            for setup, cell in texts.items():
                parts.append(f"<div><h3>{e(setup)} ({e(cell['engines'])})</h3>")
                parts.append(f"<pre>{e(cell['text'])}</pre></div>")
            parts.append("</div>")
        else:
            parts.append("<p class='note'>No extracted text.</p>")
    parts.append("</body></html>")
    return "\n".join(parts)


def _diff_table(expected: str, extracted: str, setup: str) -> tuple[str, bool]:
    """Expected (left) and extracted (right) text, paragraph by paragraph; in changed
    paragraphs the missing words are marked red and the extra words green."""
    e = html.escape
    left = [line for line in expected.splitlines() if line.strip()]
    right = [line for line in extracted.splitlines() if line.strip()]
    rows = []
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=False)
    for op, a1, a2, b1, b2 in matcher.get_opcodes():
        if op == "equal":
            rows += [("same", e(line), e(line)) for line in left[a1:a2]]
        elif op == "delete":
            rows += [("missing", e(line), "") for line in left[a1:a2]]
        elif op == "insert":
            rows += [("extra", "", e(line)) for line in right[b1:b2]]
        else:  # replace: pair the lines up and mark the words that differ
            for index in range(max(a2 - a1, b2 - b1)):
                a = left[a1 + index] if a1 + index < a2 else ""
                b = right[b1 + index] if b1 + index < b2 else ""
                rows.append(("changed", *_word_diff(a, b)))
    identical = all(kind == "same" for kind, _, _ in rows)
    body = "".join(
        f"<tr class='{kind}'><td class='left'>{a}</td><td class='right'>{b}</td></tr>"
        for kind, a, b in rows
    )
    head = f"<tr><th>Expected</th><th>Extracted ({e(setup)})</th></tr>"
    return f"<table class='diff'>{head}{body}</table>", identical


def _word_diff(a: str, b: str) -> tuple[str, str]:
    e = html.escape
    left_words, right_words = a.split(" "), b.split(" ")
    left, right = [], []
    matcher = difflib.SequenceMatcher(None, left_words, right_words, autojunk=False)
    for op, a1, a2, b1, b2 in matcher.get_opcodes():
        old, new = " ".join(left_words[a1:a2]), " ".join(right_words[b1:b2])
        if op == "equal":
            left.append(e(old))
            right.append(e(new))
        else:
            if old:
                left.append(f"<del>{e(old)}</del>")
            if new:
                right.append(f"<ins>{e(new)}</ins>")
    return " ".join(left), " ".join(right)


if __name__ == "__main__":
    raise SystemExit(main())
