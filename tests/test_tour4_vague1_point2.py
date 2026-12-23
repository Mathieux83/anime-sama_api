"""Tour 4 vague 1 point 2: quadratic/cubic regex family (audit).

Trapped pages (unclosed meta refresh tags, repeated Actualite /
Correspondance markers without their closing markup, unclosed tags
fed to clean_html, flag images followed by non-VOSTFR spans) must
parse in linear time: each trap below took seconds (meta/news/
correspondence cubic, clean_html/flag quadratic) with the old
regexes and must now finish well under a second, while legitimate
markup keeps parsing exactly as before.
"""

import json
import time

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.season import Season
from anime_sama_api.top_level import _next_url
from anime_sama_api.utils import clean_html

LIMIT_S = 1.0


def _catalogue(page: str) -> tuple[Catalogue, httpx.AsyncClient]:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=page))
    client = httpx.AsyncClient(transport=transport)
    catalogue = Catalogue("https://example.test/catalogue/one/", client=client)
    return catalogue, client


def _response(text: str) -> httpx.Response:
    return httpx.Response(
        200, text=text, request=httpx.Request("GET", "https://provider.test/")
    )


def _season_html(banner: str) -> str:
    return (
        banner
        + '<script data-source="bdd">var eps1 = '
        + json.dumps(["lien:101"])
        + ';var epsJeton = "fixture-token";var epsOrdreFinal = true;</script>'
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


async def _season_lang_ids(banner: str) -> list[str]:
    html = _season_html(banner)

    def handler(request: httpx.Request) -> httpx.Response:
        lang_id = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        if lang_id == "vostfr":
            return httpx.Response(200, text=html)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season("https://example.test/catalogue/test/saison1/", client=client)
        await season.episodes()
        return [page.lang_id for page in await season.get_all_pages()]


# --- legitimate markup keeps parsing exactly as before -----------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            '<meta http-equiv="refresh" content="0; url=https://example.test/next/">',
            "https://example.test/next/",
        ),
        (
            "<META HTTP-EQUIV='Refresh' CONTENT='0; URL=/next/;foo'>",
            "https://provider.test/next/",
        ),
        # The parser decodes the attribute first, so an entity-encoded
        # & no longer truncates the URL at its semicolon (old regex).
        (
            (
                '<meta http-equiv="refresh" '
                'content="0; url=https://example.test/?a=1&amp;b=2">'
            ),
            "https://example.test/?a=1&b=2",
        ),
        (
            (
                '<meta http-equiv="refresh" content="0">'
                '<meta http-equiv="refresh" content="0; url=/second/">'
            ),
            "https://provider.test/second/",
        ),
        ('<meta http-equiv="refresh" content="0">', None),
        # Attribute order mattered to the old regex and still does.
        (
            '<meta content="0; url=/early/" http-equiv="refresh">',
            None,
        ),
    ],
)
def test_meta_refresh_legit_markup_still_parsed(text, expected):
    assert _next_url(_response(text)) == expected


async def test_news_legit_markup_still_parsed():
    catalogue, client = _catalogue(
        "Actualité sans suite\n<div>Actualité : <span>Prévu &amp; confirmé</span></div>"
    )
    try:
        assert await catalogue.news() == "Prévu & confirmé"
    finally:
        await client.aclose()


async def test_news_capture_with_immediate_tag_still_cleaned():
    catalogue, client = _catalogue("Actualité x><b>bold</b>")
    try:
        assert await catalogue.news() == "bold"
    finally:
        await client.aclose()


async def test_correspondence_legit_markup_still_parsed():
    catalogue, client = _catalogue(
        "Correspondance libre "
        "<span><strong>correspondance\n:</strong>\n <b>ep 1</b> &amp; 2</span>"
    )
    try:
        assert await catalogue.correspondence() == "ep 1 & 2"
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("<b>One</b> &amp;  Two", "One & Two"),
        ("a < b > c", "a c"),
        ("<<a>b", "b"),
        ("unclosed <tag", "unclosed <tag"),
        ("&lt;b&gt; &nbsp; x", "<b> x"),
        ("  plain\n text ", "plain text"),
    ],
)
def test_clean_html_legit_markup_still_cleaned(value, expected):
    assert clean_html(value) == expected


async def test_flag_legit_markup_still_maps():
    lang_ids = await _season_lang_ids(
        '<img src="/img/flag_xx/FLAG_FR.PNG"><span class="x">\n VOSTFR \t</span>'
    )
    assert lang_ids == ["vostfr", "vf"]


async def test_flag_span_before_image_does_not_map():
    lang_ids = await _season_lang_ids('<span>VOSTFR</span><img src="/img/flag_fr.png">')
    assert lang_ids == ["vostfr"]


# --- trapped pages parse in linear time --------------------------------


def test_meta_refresh_trap_is_linear():
    response = _response('<meta http-equiv="refresh" ' * 2000)
    start = time.perf_counter()
    result = _next_url(response)
    elapsed = time.perf_counter() - start
    assert result is None
    assert elapsed < LIMIT_S


async def test_news_trap_is_linear():
    catalogue, client = _catalogue("Actualité a> b " * 4000)
    try:
        start = time.perf_counter()
        result = await catalogue.news()
        elapsed = time.perf_counter() - start
    finally:
        await client.aclose()
    assert result == ""
    assert elapsed < LIMIT_S


async def test_correspondence_trap_is_linear():
    catalogue, client = _catalogue("Correspondance : </strong> x " * 4000)
    try:
        start = time.perf_counter()
        result = await catalogue.correspondence()
        elapsed = time.perf_counter() - start
    finally:
        await client.aclose()
    assert result == ""
    assert elapsed < LIMIT_S


def test_clean_html_trap_is_linear():
    value = "<x " * 40000
    start = time.perf_counter()
    result = clean_html(value)
    elapsed = time.perf_counter() - start
    assert result == value.strip()
    assert elapsed < LIMIT_S


async def test_flag_trap_is_linear():
    start = time.perf_counter()
    lang_ids = await _season_lang_ids('src="flag_fr.png"><span>x</span> ' * 4000)
    elapsed = time.perf_counter() - start
    assert lang_ids == ["vostfr"]
    assert elapsed < LIMIT_S
