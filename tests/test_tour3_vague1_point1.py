"""Tour 3 vague 1 point 1: quadratic parsing family (audit finding 1).

Trapped pages (unclosed panneauAnime calls, info blocks, synopsis
paragraphs, anchors, pagination tags) must parse in linear time:
each trap below took seconds with the old regex/stack scans and must
now finish well under a second, while legitimate markup keeps
parsing exactly as before.
"""

import time

import httpx

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.top_level import AnimeSama, _next_url

LIMIT_S = 1.0


def _catalogue(page: str) -> tuple[Catalogue, httpx.AsyncClient]:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=page))
    client = httpx.AsyncClient(transport=transport)
    catalogue = Catalogue("https://example.test/catalogue/one/", client=client)
    return catalogue, client


async def test_seasons_legit_calls_still_parsed():
    page = (
        '<script>panneauAnime("Saison 1, partie 2",    "saison1/vostfr");'
        'panneauAnime("Film", "film/vf")</script>'
    )
    catalogue, client = _catalogue(page)
    try:
        seasons = await catalogue.seasons()
    finally:
        await client.aclose()
    assert [season.name for season in seasons] == ["Saison 1, partie 2", "Film"]
    assert [season.url for season in seasons] == [
        "https://example.test/catalogue/one/saison1/",
        "https://example.test/catalogue/one/film/",
    ]


async def test_seasons_oversized_argument_is_skipped_not_fatal():
    page = (
        "<script>"
        f'panneauAnime("{"a" * 600}", "saison9/vostfr");'
        'panneauAnime("Saison 1", "saison1/vostfr");</script>'
    )
    catalogue, client = _catalogue(page)
    try:
        seasons = await catalogue.seasons()
    finally:
        await client.aclose()
    assert [season.name for season in seasons] == ["Saison 1"]


async def test_seasons_fake_and_oversized_calls_skipped_real_parsed():
    # Merged point 1 + point 2 behaviour: fakes in a // comment and
    # a string are ignored (masked view), an oversized argument is
    # skipped (bounded scan), and the real call after them parses.
    page = (
        "<script>\n"
        '// panneauAnime("Piege ligne", "saison9/vostfr");\n'
        'var a = \'panneauAnime("Piege chaine", "saison8/vostfr");\';\n'
        f'panneauAnime("{"a" * 600}", "saison9/vostfr");'
        'panneauAnime("Saison 1", "saison1/vostfr");</script>'
    )
    catalogue, client = _catalogue(page)
    try:
        seasons = await catalogue.seasons()
    finally:
        await client.aclose()
    assert [(season.name, season.url) for season in seasons] == [
        ("Saison 1", "https://example.test/catalogue/one/saison1/")
    ]


async def test_info_and_synopsis_legit_markup_still_parsed():
    page = (
        '<dl class="other"><dt>Statut</dt><dd>Termine</dd></dl>'
        '<p class="x" id="synopsisText">Syn <b>opsis</b> &amp; suite</p>'
        '<dl class="bloc oe-infos large">'
        "<dt>Statut</dt> <dd>En <b>cours</b></dd>"
        "<dt>Diffusion</dt><dd>1999</dd></dl>"
    )
    catalogue, client = _catalogue(page)
    try:
        assert await catalogue.state() == "En cours"
        assert await catalogue.year() == 1999
        assert await catalogue.synopsis() == "Syn opsis & suite"
    finally:
        await client.aclose()


def test_anchor_legit_markup_still_detected():
    response = httpx.Response(
        200,
        text=(
            "<a>no href</a>"
            "<a href='https://example.test/next/'>"
            "<span>ACCEDER</span> &#224; <b>Anime-Sama</b></a>"
        ),
        request=httpx.Request("GET", "https://provider.test/"),
    )
    assert _next_url(response) == "https://example.test/next/"


def test_pagination_legit_markup_still_parsed():
    html = (
        "<div>" * 50
        + "</span>" * 50
        + '<div id="list_pagination">'
        + '<a href="/catalogue/?page=2">2</a>'
        + '<a href="/catalogue/?page=3">3</a></div>'
        + "</div>" * 50
    )
    assert AnimeSama._last_search_page(html) == 3


async def test_panneau_anime_trap_is_linear():
    catalogue, client = _catalogue(
        "<script>" + 'panneauAnime("x", "y' * 500 + "</script>"
    )
    try:
        start = time.perf_counter()
        seasons = await catalogue.seasons()
        elapsed = time.perf_counter() - start
    finally:
        await client.aclose()
    assert seasons == []
    assert elapsed < LIMIT_S


async def test_info_block_trap_is_linear():
    catalogue, client = _catalogue('<dl class="oe-infos">' * 4000)
    try:
        start = time.perf_counter()
        state = await catalogue.state()
        elapsed = time.perf_counter() - start
    finally:
        await client.aclose()
    assert state == ""
    assert elapsed < LIMIT_S


async def test_synopsis_trap_is_linear():
    catalogue, client = _catalogue('<p id="synopsisText">' * 4000)
    try:
        start = time.perf_counter()
        synopsis = await catalogue.synopsis()
        elapsed = time.perf_counter() - start
    finally:
        await client.aclose()
    assert synopsis == ""
    assert elapsed < LIMIT_S


def test_anchor_trap_is_linear():
    response = httpx.Response(
        200,
        text='<a href="https://example.test/x">text ' * 4000,
        request=httpx.Request("GET", "https://provider.test/"),
    )
    start = time.perf_counter()
    result = _next_url(response)
    elapsed = time.perf_counter() - start
    assert result is None
    assert elapsed < LIMIT_S


def test_pagination_orphan_end_tags_are_linear():
    html = "<div>" * 8000 + "</span>" * 8000
    start = time.perf_counter()
    result = AnimeSama._last_search_page(html)
    elapsed = time.perf_counter() - start
    assert result == 1
    assert elapsed < LIMIT_S


def test_pagination_deep_stack_anchors_are_linear():
    html = "<div>" * 8000 + '<a href="/catalogue/?page=2">2</a>' * 8000
    start = time.perf_counter()
    result = AnimeSama._last_search_page(html)
    elapsed = time.perf_counter() - start
    assert result == 1
    assert elapsed < LIMIT_S
