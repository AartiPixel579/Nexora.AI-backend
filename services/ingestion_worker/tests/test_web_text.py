"""Web pages to text (0019) on small fixed pages in English, Hindi, Spanish, French and German."""

from __future__ import annotations

import pytest
import trafilatura
import urllib3

from ingestion import web_text
from ingestion.web_text import MIN_WORDS, count_words, page_to_text

# One help-centre article per language (written for these tests)
ARTICLES = {
    "en": (
        "Refunds and returns",
        "Refunds are paid within fourteen days after we receive the returned item. "
        "You can change your delivery address until the order has been packed. "
        "Damaged products must be reported within forty eight hours of delivery. ",
    ),
    "hi": (
        "रिफंड और वापसी",
        "सामान वापस मिलने के बाद चौदह दिनों के भीतर पैसा लौटाया जाता है। "
        "ऑर्डर पैक होने से पहले आप डिलीवरी का पता बदल सकते हैं। "
        "खराब सामान की शिकायत डिलीवरी के अड़तालीस घंटों के भीतर करें। ",
    ),
    "es": (
        "Reembolsos y devoluciones",
        "Los reembolsos se pagan en un plazo de catorce días después de recibir el artículo. "
        "Puede cambiar la dirección de entrega hasta que el pedido esté empaquetado. "
        "Los productos dañados deben comunicarse en las cuarenta y ocho horas siguientes. ",
    ),
    "fr": (
        "Remboursements et retours",
        "Les remboursements sont versés dans les quatorze jours après réception de l'article. "
        "Vous pouvez modifier l'adresse de livraison jusqu'à l'emballage de la commande. "
        "Les produits endommagés doivent être signalés dans les quarante-huit heures. ",
    ),
    "de": (
        "Erstattungen und Rücksendungen",
        "Erstattungen werden innerhalb von vierzehn Tagen nach Erhalt der Ware gezahlt. "
        "Sie können die Lieferadresse ändern, bis die Bestellung verpackt ist. "
        "Beschädigte Produkte müssen innerhalb von achtundvierzig Stunden gemeldet werden. ",
    ),
}
MENU = "Home Products Pricing Careers Blog Login"
FOOTER = "Privacy policy Terms of use Imprint Contact"
COOKIES = "We use cookies to improve your experience. Accept all Reject all Settings"


def article_page(lang: str, main_tag: str = "main") -> str:
    title, text = ARTICLES[lang]
    close = main_tag.split()[0]
    return (
        f'<html lang="{lang}"><head><meta charset="utf-8"><title>{title}</title>'
        f"<style>p {{color: red}}</style><script>var tracking = 'not text';</script></head>"
        f'<body><div id="cookie-banner" class="consent">{COOKIES}</div>'
        f"<header><a href='/'>Logo</a></header><nav>{MENU}</nav>"
        f"<{main_tag}><h1>{title}<a class='headerlink' href='#t'>¶</a></h1>"
        f"<p>{text * 2}</p><h2>{title} (2)</h2><ul><li>{text}</li><li>{text}</li></ul>"
        f"<p>Read the <a href='/terms'>terms</a> first.</p></{close}>"
        f"<aside>Related: {MENU}</aside><footer>{FOOTER}</footer>"
        "<button>Chat with us</button></body></html>"
    )


@pytest.mark.parametrize("lang", ARTICLES)
def test_article_keeps_the_main_text_and_drops_the_page_frame(lang):
    title, text = ARTICLES[lang]
    result = page_to_text(article_page(lang).encode("utf-8"))

    assert result.method == "rules"
    assert result.title == title
    assert f"# {title}" in result.markdown and f"## {title} (2)" in result.markdown
    assert text.split(". ")[0].split("। ")[0] in result.markdown  # first sentence, any script
    assert "- " in result.markdown  # the list
    assert "Read the terms first." in result.markdown  # link text kept, address dropped
    for frame in ("Careers", "Imprint", "cookies", "Chat with us", "tracking", "color", "¶"):
        assert frame not in result.markdown, frame
    assert "/terms" not in result.markdown
    assert result.words == count_words(result.markdown) >= MIN_WORDS


@pytest.mark.parametrize("lang", ["hi", "de"])
def test_non_utf8_text_and_entities_survive(lang):
    title, text = ARTICLES[lang]
    page = article_page(lang).replace("<p>", "<p>A&nbsp;&amp;&nbsp;B ", 1)
    result = page_to_text(page.encode("utf-8"))
    assert "A & B" in result.markdown.replace("\xa0", " ")
    assert title in result.markdown


@pytest.mark.parametrize("lang", ["es", "fr"])
def test_article_element_and_role_main_also_count(lang):
    for tag in ("article", 'div role="main"'):
        result = page_to_text(article_page(lang, tag).encode())
        assert result.method == "rules", tag
        assert ARTICLES[lang][0] in result.markdown


def test_the_largest_main_content_element_wins():
    small = "<article><p>Teaser: read our new guide.</p></article>"
    page = article_page("en").replace("<main>", small + "<main>")
    assert "Refunds are paid" in page_to_text(page).markdown


@pytest.mark.parametrize("lang", ["en", "hi", "es", "fr", "de"])
def test_pages_without_main_content_use_trafilatura(lang):
    title, text = ARTICLES[lang]
    page = (
        f"<html><head><title>{title}</title></head><body><nav>{MENU}</nav>"
        f"<div class='content'><h1>{title}</h1><p>{text * 3}</p><p>{text * 2}</p></div>"
        f"<footer>{FOOTER}</footer></body></html>"
    )
    result = page_to_text(page.encode("utf-8"))
    assert result.method == "trafilatura"
    assert text.split(" ")[0] in result.markdown
    assert "Careers" not in result.markdown and "Imprint" not in result.markdown


def test_tables_become_markdown_tables():
    rows = "".join(
        f"<tr><td>{name}</td><td>{price} EUR</td></tr>"
        for name, price in [("Material de oficina", "18,00"), ("Carpetas", "2,50")]
    )
    page = article_page("es").replace(
        "</main>", f"<table><tr><th>Artículo</th><th>Precio</th></tr>{rows}</table></main>"
    )
    markdown = page_to_text(page).markdown
    assert "| Artículo | Precio |" in markdown
    assert "| Carpetas | 2,50 EUR |" in markdown


def test_code_blocks_stay_code_blocks():
    code = "<pre><code>def refund(order):\n    return order.total</code></pre>"
    page = article_page("en").replace("</main>", code + "</main>")
    markdown = page_to_text(page).markdown
    assert "```\ndef refund(order):\n    return order.total\n```" in markdown


def test_link_list_pages_keep_their_link_texts():
    links = "".join(
        f"<li><a href='/guide/{i}'>Guide number {i} about returns</a></li>" for i in range(20)
    )
    page = (
        f"<html><body><nav>{MENU}</nav>"
        f"<main><h1>All guides</h1><ul>{links}</ul></main></body></html>"
    )
    result = page_to_text(page)
    assert result.method == "rules"
    assert "- Guide number 7 about returns" in result.markdown
    assert "/guide/7" not in result.markdown


def test_almost_empty_pages_are_left_out():
    page = (
        "<html><head><title>Loading</title></head>"
        f"<body><nav>{MENU}</nav><main><p>Loading…</p></main></body></html>"
    )
    result = page_to_text(page)
    assert result.method == "empty"
    assert result.markdown == ""
    assert result.title == "Loading"


@pytest.mark.parametrize("body", [b"", b"   ", "not html at all"])
def test_nothing_readable(body):
    assert page_to_text(body).method == "empty"


def test_a_long_element_with_cookie_in_its_class_is_kept():
    # Only small banners are removed: an article about cookies must survive
    page = article_page("en").replace("<main>", '<main class="cookie-recipes">')
    assert page_to_text(page).method == "rules"


def test_trafilatura_never_fetches_anything(monkeypatch):
    """0019: robots.txt, domain limits and the private-IP check stay in Scrapy."""

    def no_network(*args, **kwargs):
        raise AssertionError("web_text must not use the network")

    monkeypatch.setattr(trafilatura, "fetch_url", no_network)
    monkeypatch.setattr(trafilatura.downloads, "fetch_url", no_network)
    monkeypatch.setattr(urllib3.PoolManager, "request", no_network)
    monkeypatch.setattr(urllib3.PoolManager, "urlopen", no_network)
    for lang in ARTICLES:
        page = article_page(lang).replace("<main>", "<div>").replace("</main>", "</div>")
        assert page_to_text(page.encode()).words >= MIN_WORDS

    source = open(web_text.__file__, encoding="utf-8").read()
    assert "fetch_url" not in source and "url=" not in source


# ---------------------------------------------------------------------
# Links keep their address (decision 0025)
# ---------------------------------------------------------------------
LINK_PAGE = (
    "<html><body><nav><a href='/menu'>Menu</a></nav><main><h1>Studios</h1><p>"
    "Procyra runs procure to pay for you. <a href='https://procyra.example.com/'>Open Studio</a>"
    ", <a href='/pricing'>see prices</a>, <a href='../docs/guide.pdf'>the guide</a>, "
    "<a href='javascript:alert(1)'>Bad</a>, <a href='mailto:team@example.com'>Mail us</a>, "
    "<a href='tel:+911234567890'>Call</a>, <a href='#top'>Top</a>, "
    "<a href='https://example.com/" + "x" * 400 + "'>Long</a>, "
    "<a href='https://example.com/a(b)'>Brackets</a>.</p><p>" + "word " * 60 + "</p></main>"
    "<footer><a href='/imprint'>Imprint</a></footer></body></html>"
)


def test_links_in_the_main_content_keep_their_address():
    text = page_to_text(LINK_PAGE.encode(), page_address="https://example.com/studios/procyra")

    assert "[Open Studio](https://procyra.example.com/)" in text.markdown
    assert "[see prices](https://example.com/pricing)" in text.markdown  # made absolute
    assert "[the guide](https://example.com/docs/guide.pdf)" in text.markdown
    for words in ("Bad", "Mail us", "Call", "Top", "Long", "Brackets"):  # words only
        assert f"[{words}]" not in text.markdown and words in text.markdown
    assert "javascript" not in text.markdown and "mailto" not in text.markdown
    assert "Menu" not in text.markdown and "Imprint" not in text.markdown  # page frame


def test_without_the_page_address_only_absolute_links_keep_one():
    text = page_to_text(LINK_PAGE.encode())

    assert "[Open Studio](https://procyra.example.com/)" in text.markdown
    assert "[see prices]" not in text.markdown and "see prices" in text.markdown


def test_link_addresses_are_not_counted_as_words():
    with_links = "[Open Studio](https://procyra.example.com/a/b/c/d/e/f)"
    assert count_words(with_links) == count_words("Open Studio") == 2


# Pages without <main>: trafilatura's text gets the page's links back (0025 follow-up)
# ---------------------------------------------------------------------
FORMS = [
    ("/files/cghs-renewal.pdf", "Application Form for renewal of CGHS Card (Serving Employees)"),
    ("/files/cghs-add.pdf", "Application Form for Addition/Deletion (CGHS card)"),
    ("/files/cghs.pdf", "Application Form for CGHS card"),
]
FORMS_PAGE = (
    "<html><head><title>Forms</title></head><body>"
    "<div id='top'><a href='/'>Home</a> <a href='/about'>About us</a></div>"
    "<nav><a href='/menu-page'>Medical Facilities</a></nav><div class='region-content'><ul>"
    + "".join(
        f"<li><a href='{href}'>{words}</a> (Format: PDF, Language: English, Size: 418 KB)</li>"
        for href, words in FORMS
    )
    + "<li>Ask at the <a href='https://other.example.com/desk'>help desk</a> and the "
    "<a href='https://other.example.com/desk-2'>help desk</a> of the office.</li>"
    "</ul></div></body></html>"
)


def test_pages_without_main_content_keep_their_link_addresses():
    text = page_to_text(FORMS_PAGE.encode(), page_address="https://www.example.ac.in/content/Forms")

    assert text.method == "trafilatura"
    for href, words in FORMS:
        assert f"[{words}](https://www.example.ac.in{href})" in text.markdown
    assert "[Home]" not in text.markdown  # one word: too common to place
    assert "[help desk]" not in text.markdown  # two addresses: unclear which is meant
    assert "menu-page" not in text.markdown  # page frame stays out


def test_put_back_links_do_not_change_the_word_count():
    with_address = page_to_text(FORMS_PAGE.encode(), page_address="https://www.example.ac.in/")
    without = page_to_text(FORMS_PAGE.encode())
    assert with_address.words == without.words


def test_put_back_links_never_land_inside_another_link():
    links = {
        "Application Form for CGHS card": "https://a.example/long.pdf",
        "CGHS card": "https://a.example/short.pdf",
    }
    markdown = web_text._with_links("Application Form for CGHS card\nCGHS card help", links)
    assert markdown == (
        "[Application Form for CGHS card](https://a.example/long.pdf)\n"
        "[CGHS card](https://a.example/short.pdf) help"
    )
