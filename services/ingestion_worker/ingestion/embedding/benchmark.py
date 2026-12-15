"""Embedding benchmark for decision 0017: which vector size finds the right chunk (B16 - Kiran).

    python -m ingestion.embedding.benchmark local-documents [--dimensions 1536,768]
                                            [--texts hybrid-gemini,rich-docling] [--pause 15]

Input (all in the git-ignored test folder, public documents only):
- results/<setup>/<file>.md   the texts the B15 evaluation already extracted: nothing is read
                              again. The first folder in --texts that has a file wins (DOCX
                              files are only in rich-docling).
- embedding-questions.csv     id,language,question,answer,file
    language  free label used to group the results, e.g. en, hi, hi-en (Hindi question,
              English text)
    answer    words copied from the text that answers the question; a chunk counts as right
              when it contains them (punctuation, Markdown and case are ignored). Several
              possible answers (e.g. the English and the Hindi text): separate them with ||
    file      optional: the answer must come from this file

The texts are cut into chunks (paragraphs up to --chunk-chars per page), embedded once per
size with RETRIEVAL_DOCUMENT, the questions with RETRIEVAL_QUERY, and every question is
searched in all chunks of all files (like one tenant with many documents).
Reported per size and question language: recall@1, recall@5 (a right chunk among the first
1 / 5) and MRR (1 / rank of the first right chunk, 0 after rank 10), plus the questions
whose right chunk was not first at the first size, with the chunk found instead.

Vectors are kept in results/embedding/<model>@<size>.jsonl: running again embeds only new
or changed chunks and questions (after a crash, Ctrl+C or new questions).
Free tier (GEMINI_API_KEY): public test documents only (0018); --pause 15 keeps big batches
under its token-per-minute limit ("too many requests" is retried anyway).
No Django: runs with the worker's environment variables only.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from ingestion.embedding.gemini_embedder import (
    DEFAULT_MODEL,
    DOCUMENT,
    QUERY,
    GeminiEmbedder,
)

PAGE_MARKER = re.compile(r"^<!-- page (\d+) -->\s*$", re.MULTILINE)
QUESTION_FIELDS = ["id", "language", "question", "answer", "file"]
TOP = 5
MRR_DEPTH = 10


@dataclass
class Chunk:
    file: str
    page: int | None
    index: int
    text: str

    @property
    def name(self) -> str:
        return f"{self.file} p{self.page if self.page is not None else '-'} #{self.index}"


# ----------------------------------------------------------------------------- texts
def read_texts(results: Path, setups: list[str]) -> dict[str, str]:
    """{file: extracted Markdown}; the first setup folder that has a file wins."""
    texts: dict[str, str] = {}
    for setup in setups:
        folder = results / setup
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.md")):
            texts.setdefault(path.name[: -len(".md")], path.read_text(encoding="utf-8"))
    return texts


def split_into_chunks(file: str, markdown: str, max_chars: int) -> list[Chunk]:
    """Paragraphs joined up to max_chars, never across pages; longer paragraphs by words.
    (A benchmark chunker; B16's own chunker replaces it.)"""
    chunks: list[Chunk] = []
    for page, text in _pages(markdown):
        current: list[str] = []
        size = 0
        for paragraph in _paragraphs(text, max_chars):
            if current and size + len(paragraph) + 2 > max_chars:
                chunks.append(Chunk(file, page, len(chunks), "\n\n".join(current)))
                current, size = [], 0
            current.append(paragraph)
            size += len(paragraph) + 2
        if current:
            chunks.append(Chunk(file, page, len(chunks), "\n\n".join(current)))
    return chunks


def _pages(markdown: str) -> list[tuple[int | None, str]]:
    matches = list(PAGE_MARKER.finditer(markdown))
    if not matches:
        return [(None, markdown)]
    pages = []
    if markdown[: matches[0].start()].strip():
        pages.append((None, markdown[: matches[0].start()]))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(markdown)
        pages.append((int(match.group(1)), markdown[match.end() : end]))
    return pages


def _paragraphs(text: str, max_chars: int) -> list[str]:
    result = []
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        while len(paragraph) > max_chars:
            cut = paragraph.rfind(" ", 0, max_chars)
            cut = cut if cut > 0 else max_chars
            result.append(paragraph[:cut].strip())
            paragraph = paragraph[cut:].strip()
        if paragraph:
            result.append(paragraph)
    return result


# ------------------------------------------------------------------------- questions
def read_questions(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    questions = []
    for number, row in enumerate(rows, start=2):  # line 1 is the header
        row = {k: (row.get(k) or "").strip() for k in QUESTION_FIELDS}
        if not row["question"] or not row["answer"]:
            raise ValueError(f"{path.name} line {number}: question and answer are required")
        row["id"] = row["id"] or f"q{number - 1}"
        row["language"] = row["language"] or "-"
        questions.append(row)
    return questions


def comparable(text: str) -> str:
    """Words only (letters, combining marks such as Hindi vowel signs, digits), lower case:
    `| Gold | 290 INR |` and `Gold 290 INR` compare equal."""
    text = unicodedata.normalize("NFKC", text).lower()
    kept = "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in text)
    return " ".join(kept.split())


def is_right(chunk: Chunk, question: dict) -> bool:
    if question["file"] and chunk.file != question["file"]:
        return False
    text = f" {comparable(chunk.text)} "
    return any(f" {comparable(a)} " in text for a in question["answer"].split("||") if a.strip())


# ---------------------------------------------------------------------------- vectors
class VectorStore:
    """Vectors of one model and size on disk, so a run continues where it stopped."""

    def __init__(self, path: Path):
        self.path = path
        self.vectors: dict[str, list[float]] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    self.vectors[row["key"]] = row["vector"]

    @staticmethod
    def key(task_type: str, text: str) -> str:
        return hashlib.sha256(f"{task_type}\n{text}".encode()).hexdigest()

    def embed(self, embedder: GeminiEmbedder, texts: list[str], task_type: str) -> list:
        new = (t for t in texts if self.key(task_type, t) not in self.vectors)
        missing = list(dict.fromkeys(new))  # each text once, in order
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for start in range(0, len(missing), embedder.batch_size):
            batch = missing[start : start + embedder.batch_size]
            vectors = embedder.embed(batch, task_type)
            with self.path.open("a", encoding="utf-8") as file:  # saved per call
                for text, vector in zip(batch, vectors, strict=True):
                    key = self.key(task_type, text)
                    self.vectors[key] = vector
                    rounded = [round(x, 6) for x in vector]
                    file.write(json.dumps({"key": key, "vector": rounded}) + "\n")
        return [self.vectors[self.key(task_type, t)] for t in texts]


# ----------------------------------------------------------------------------- search
def rank(question_vector: list[float], chunk_vectors: list[list[float]]) -> list[int]:
    """Chunk positions, most similar first (vectors have length 1: dot = cosine)."""
    scores = [sum(a * b for a, b in zip(question_vector, v, strict=True)) for v in chunk_vectors]
    return sorted(range(len(scores)), key=lambda i: -scores[i])


def evaluate(questions: list[dict], chunks: list[Chunk], rankings: list[list[int]]) -> list[dict]:
    results = []
    for question, order in zip(questions, rankings, strict=True):
        right = {i for i, chunk in enumerate(chunks) if is_right(chunk, question)}
        position = next((p for p, i in enumerate(order[:MRR_DEPTH]) if i in right), None)
        results.append(
            {
                "question": question,
                "rank": None if position is None else position + 1,
                "top": chunks[order[0]] if order else None,
            }
        )
    return results


def scores(results: list[dict]) -> dict:
    count = len(results)
    if not count:
        return {"questions": 0, "recall@1": 0.0, "recall@5": 0.0, "mrr": 0.0}
    ranks = [r["rank"] for r in results]
    return {
        "questions": count,
        "recall@1": sum(1 for r in ranks if r == 1) / count,
        "recall@5": sum(1 for r in ranks if r is not None and r <= TOP) / count,
        "mrr": sum(1 / r for r in ranks if r is not None) / count,
    }


# ---------------------------------------------------------------------------- summary
def summarise(model: str, runs: list[dict], chunks: list[Chunk], unanswerable: list[dict]) -> str:
    lines = [
        "# Embedding benchmark (0017)",
        "",
        f"Model `{model}`, {len(chunks)} chunks from "
        f"{len({c.file for c in chunks})} files, {sum(len(c.text) for c in chunks)} characters.",
        "",
        "| Size | Questions | Language | Recall@1 | Recall@5 | MRR | Seconds per chunk |",
        "|---|---|---|---|---|---|---|",
    ]
    for run in runs:
        groups: dict[str, list[dict]] = {}
        for result in run["results"]:
            groups.setdefault(result["question"]["language"], []).append(result)
        for label, members in [("all", run["results"]), *sorted(groups.items())]:
            s = scores(members)
            lines.append(
                f"| {run['dimensions']} | {s['questions']} | {label} | {s['recall@1']:.0%} | "
                f"{s['recall@5']:.0%} | {s['mrr']:.2f} | {run['seconds_per_chunk']} |"
            )
    if runs:
        first = runs[0]
        missed = [r for r in first["results"] if r["rank"] != 1]
        title = f"## Not first at {first['dimensions']} (a miss when not in the first {TOP})"
        lines += ["", title, ""]
        if not missed:
            lines.append("None.")
        for result in missed:
            q, top = result["question"], result["top"]
            found = f"rank {result['rank']}" if result["rank"] else f"not in the first {MRR_DEPTH}"
            start = " ".join(top.text.split())[:120] if top else ""
            lines.append(f"- {q['id']} ({q['language']}) {q['question']} -> {found}; "
                         f"first result {top.name if top else '-'}: \"{start}\"")  # fmt: skip
    if unanswerable:
        lines += ["", "## Questions left out: their answer is in no chunk", ""]
        for q in unanswerable:
            where = f" in {q['file']}" if q["file"] else ""
            lines.append(f'- {q["id"]}: answer "{q["answer"]}"{where}')
    lines += [
        "",
        "Seconds per chunk: the answering calls only (no pauses), `cached` when every vector",
        "came from an earlier run.",
    ]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------- main
def main(argv: list[str] | None = None, client=None) -> int:
    parser = argparse.ArgumentParser(description="Embedding benchmark for decision 0017 (B16).")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--questions", default="embedding-questions.csv")
    parser.add_argument("--texts", default="hybrid-gemini,rich-docling",
                        help="result folders with the extracted texts, first one wins")  # fmt: skip
    parser.add_argument("--dimensions", default="1536,768")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--chunk-chars", type=int, default=1200)
    parser.add_argument("--batch-size", type=int, default=20, help="texts per call (Vertex: 1)")
    parser.add_argument("--pause", type=float, default=0.0, help="seconds between calls")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="    %(message)s")

    folder = args.folder.resolve()
    results_folder = folder / "results"
    texts = read_texts(results_folder, [s.strip() for s in args.texts.split(",") if s.strip()])
    if not texts:
        parser.error(f"no extracted texts in {results_folder}/<{args.texts}>: run B15 evaluate")
    questions_path = folder / args.questions
    if not questions_path.exists():
        parser.error(f"{questions_path} not found (columns: {','.join(QUESTION_FIELDS)})")
    questions = read_questions(questions_path)
    unknown = sorted({q["file"] for q in questions if q["file"] and q["file"] not in texts})
    if unknown:
        parser.error(f"files in {args.questions} without an extracted text: {unknown}")
    try:
        sizes = [int(s) for s in args.dimensions.split(",") if s.strip()]
    except ValueError:
        parser.error("--dimensions: numbers like 1536,768")

    chunks = [
        chunk
        for file, text in sorted(texts.items())
        for chunk in split_into_chunks(file, text, args.chunk_chars)
    ]
    unanswerable = [q for q in questions if not any(is_right(c, q) for c in chunks)]
    questions = [q for q in questions if q not in unanswerable]
    left_out = f" ({len(unanswerable)} left out: answer in no chunk)" if unanswerable else ""
    print(f"{len(chunks)} chunks from {len(texts)} files, {len(questions)} questions{left_out}")

    runs = []
    for size in sizes:
        embedder = GeminiEmbedder(
            model=args.model, dimensions=size, batch_size=args.batch_size,
            min_seconds_between_calls=args.pause, client=client,
        )  # fmt: skip
        store = VectorStore(results_folder / "embedding" / f"{embedder.label}.jsonl")
        print(f"- {embedder.label}", flush=True)
        chunk_vectors = store.embed(embedder, [c.text for c in chunks], DOCUMENT)
        chunk_stats = (embedder.stats.texts, embedder.stats.seconds)
        question_vectors = store.embed(embedder, [q["question"] for q in questions], QUERY)
        rankings = [rank(v, chunk_vectors) for v in question_vectors]
        texts_done, seconds = chunk_stats
        runs.append(
            {
                "dimensions": size,
                "results": evaluate(questions, chunks, rankings),
                "seconds_per_chunk": f"{seconds / texts_done:.3f}" if texts_done else "cached",
            }
        )

    summary = summarise(args.model, runs, chunks, unanswerable)
    out = results_folder / "embedding" / "summary.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(summary, encoding="utf-8")
    print("\n" + summary + f"\nSaved: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
