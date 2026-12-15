"""B16's chunker on small Markdown texts in English, Hindi, Spanish, French and German."""

from __future__ import annotations

import re

import pytest

from ingestion.chunking import clean_markdown, estimate_tokens, split_markdown

SENTENCES = {
    "en": "Refunds are paid within fourteen days after we receive the returned item.",
    "hi": "सामान वापस मिलने के बाद चौदह दिनों के भीतर पैसा लौटाया जाता है।",
    "es": "Los reembolsos se pagan en un plazo de catorce días después de recibir el artículo.",
    "fr": "Les remboursements sont versés dans les quatorze jours après réception de l'article.",
    "de": "Erstattungen werden innerhalb von vierzehn Tagen nach Erhalt der Ware gezahlt.",
}
HEADINGS = {
    "en": ("Refunds", "Returns"),
    "hi": ("रिफंड", "वापसी"),
    "es": ("Reembolsos", "Devoluciones"),
    "fr": ("Remboursements", "Retours"),
    "de": ("Erstattungen", "Rücksendungen"),
}


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text)


def document(lang: str, paragraphs: int = 3, repeat: int = 4) -> str:
    first, second = HEADINGS[lang]
    body = "\n\n".join(" ".join([SENTENCES[lang]] * repeat) for _ in range(paragraphs))
    return f"# {first}\n\n{body}\n\n## {second}\n\n{body}\n"


# ------------------------------------------------------------------- five languages
@pytest.mark.parametrize("lang", SENTENCES)
def test_every_word_is_kept_and_no_chunk_is_too_large(lang):
    markdown = document(lang, paragraphs=6, repeat=6)
    chunks = split_markdown(markdown, title="Help", max_tokens=200, overlap_tokens=0)

    assert len(chunks) > 2
    assert all(c.tokens <= 200 for c in chunks)
    assert words("\n".join(c.content for c in chunks)) == words(markdown)  # in order, no loss
    first, second = HEADINGS[lang]
    assert chunks[0].section == (first,)
    assert chunks[-1].section == (first, second)
    assert chunks[-1].embed_text.startswith(f"Help › {first} › {second}\n\n")


def test_hindi_text_counts_more_tokens_per_character():
    english, hindi = SENTENCES["en"], SENTENCES["hi"]
    assert estimate_tokens(hindi) / len(hindi) > estimate_tokens(english) / len(english)
    assert estimate_tokens("") == 0


# ----------------------------------------------------------------- sections and size
def test_a_heading_starts_a_new_chunk():
    markdown = document("en", paragraphs=2, repeat=5)  # each section > min_tokens
    chunks = split_markdown(markdown)
    assert [c.section for c in chunks] == [("Refunds",), ("Refunds", "Returns")]
    assert chunks[1].content.startswith("## Returns")


def test_tiny_sections_are_joined_with_the_next():
    markdown = "# Help\n\nShort intro.\n\n## Contact\n\nCall us.\n\n## Hours\n\nMonday to Friday.\n"
    chunks = split_markdown(markdown)
    assert len(chunks) == 1
    assert chunks[0].section == ("Help",)
    assert "## Hours" in chunks[0].content


def test_a_heading_is_never_left_at_the_end_of_a_chunk():
    long = " ".join([SENTENCES["en"]] * 14)
    markdown = f"# A\n\n{long}\n\n## B\n\n{long}\n"
    chunks = split_markdown(markdown, max_tokens=230, min_tokens=10_000)  # joins sections
    assert all(not c.content.rstrip().endswith("## B") for c in chunks)
    assert any(c.content.startswith("## B") for c in chunks)


def test_long_paragraphs_are_split_by_sentences_with_overlap():
    sentences = [f"Sentence number {i} explains one rule of the refund policy." for i in range(40)]
    chunks = split_markdown("# Policy\n\n" + " ".join(sentences), max_tokens=120, overlap_tokens=30)

    assert len(chunks) > 2
    assert all(c.tokens <= 120 for c in chunks)
    for previous, chunk in zip(chunks, chunks[1:], strict=False):
        last_sentence = previous.content.split(". ")[-1].rstrip(".")
        overlap = chunk.content.split("\n\n")[0]
        assert last_sentence in overlap  # the end of the previous chunk is repeated first
        assert estimate_tokens(overlap) <= 30
    assert all(c.section == ("Policy",) for c in chunks)


def test_hindi_sentences_split_at_the_danda():
    text = " ".join([SENTENCES["hi"]] * 30)
    chunks = split_markdown(text, max_tokens=100, overlap_tokens=0)
    assert len(chunks) > 1
    assert all(c.content.endswith("।") for c in chunks)


def test_one_endless_sentence_is_split_by_words():
    chunks = split_markdown("word " * 2000, max_tokens=100)
    assert len(chunks) > 5 and all(c.tokens <= 100 for c in chunks)


# --------------------------------------------------------------------- tables, code
TABLE = "| Plan | Price |\n|---|---|\n" + "\n".join(
    f"| Plan {i} | {i * 10} INR |" for i in range(60)
)


def test_a_table_that_fits_stays_whole():
    markdown = "# Prices\n\n" + "\n".join(TABLE.split("\n")[:6])
    chunks = split_markdown(markdown)
    assert len(chunks) == 1 and "| Plan 3 | 30 INR |" in chunks[0].content


def test_a_large_table_is_split_by_rows_with_its_header():
    chunks = split_markdown("# Prices\n\n" + TABLE, max_tokens=150)
    assert len(chunks) > 1
    for chunk in chunks:
        table = chunk.content[chunk.content.index("| Plan | Price |") :]
        assert table.startswith("| Plan | Price |\n|---|---|\n")
    rows = [r for c in chunks for r in c.content.split("\n") if re.match(r"\| Plan \d", r)]
    assert rows == [f"| Plan {i} | {i * 10} INR |" for i in range(60)]


def test_code_blocks_are_not_cut_and_large_ones_keep_their_fences():
    small = "```\ndef refund(order):\n    return order.total\n```"
    chunks = split_markdown(f"# Code\n\nText before.\n\n{small}\n\nText after.")
    assert small in chunks[0].content

    big = "```python\n" + "\n".join(f"x{i} = {i}  # line {i}" for i in range(200)) + "\n```"
    chunks = split_markdown(f"# Code\n\n{big}", max_tokens=150)
    assert len(chunks) > 1
    assert all(c.content.count("```") % 2 == 0 for c in chunks)
    assert all("```python" in c.content for c in chunks)


def test_lists_stay_together():
    items = "\n".join(f"- Step {i}: open the page" for i in range(5))
    chunks = split_markdown(f"# Steps\n\n{items}")
    assert items in chunks[0].content


# -------------------------------------------------------------------- pages, forms
def test_pdf_pages_are_recorded():
    page_1 = " ".join([SENTENCES["en"]] * 4)
    page_2 = " ".join([SENTENCES["de"]] * 4)
    markdown = f"<!-- page 1 -->\n\n# Policy\n\n{page_1}\n\n<!-- page 2 -->\n\n{page_2}\n"
    chunks = split_markdown(markdown)
    assert (chunks[0].page_start, chunks[0].page_end) == (1, 2)
    assert "<!-- page" not in chunks[0].content

    no_pages = split_markdown("Text from a web page or a DOCX file.")
    assert (no_pages[0].page_start, no_pages[0].page_end) == (None, None)


def test_fill_in_lines_are_shortened():
    docling_form = (
        "# FORMULARIO\n\n**Número de referencia:** " + "\\_" * 40 + "\n\n"
        "Nombre: "
        + "_" * 30
        + "\n\nFecha: "
        + "." * 20
        + "\n\n| a | b |\n|------|------|\n| 1 | 2 |"
    )
    cleaned = clean_markdown(docling_form)
    assert "**Número de referencia:** ___" in cleaned
    assert "Nombre: ___" in cleaned and "Fecha: ___" in cleaned
    assert "|------|------|" in cleaned  # a table separator is not a fill-in line
    assert split_markdown(docling_form)[0].tokens < 40


@pytest.mark.parametrize(
    "markdown", ["", "   \n\n", "<!-- page 1 -->\n\n<!-- page 2 -->", "# Only a title"]
)
def test_nothing_to_chunk(markdown):
    assert split_markdown(markdown) == []


def test_chunks_are_numbered_and_titled():
    chunks = split_markdown(document("fr", paragraphs=4, repeat=5), title="FAQ", max_tokens=150)
    assert [c.index for c in chunks] == list(range(len(chunks)))
    assert all(c.title == "FAQ" for c in chunks)
