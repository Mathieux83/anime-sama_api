"""Parsing bounds for trapped pages and hostile payloads.

Oversized counters and integers, quadratic regex traps, deep JSON,
memory-amplifying JS views, and unbounded collections (catalogue
cards, seasons, episode names, players) must stay bounded or fail
as LinkError, while legitimate markup keeps parsing as before.
"""

import json
import logging
import time
import tracemalloc
from pathlib import Path

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.episode import Episode, Languages, Players
from anime_sama_api.langs import LangId
from anime_sama_api.link_resolver import (
    LinkError,
    LinkResolver,
    _js_views,
    page_js_views,
    parse_page,
)
from anime_sama_api.season import Season, SeasonLangPage
from anime_sama_api.top_level import (
    AnimeSama,
    _CatalogueCardParser,
    _next_url,
    _read_cached_site_url,
)
from anime_sama_api.utils import clean_html
from tests.helpers import _catalogue

# Giant digit counters are bounded, never ValueError.

GIANT = "9" * 5000


def _catalogue_from_page(page: str) -> Catalogue:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=page))
    return Catalogue(
        "https://example.test/catalogue/one/",
        client=httpx.AsyncClient(transport=transport),
    )


def _infos(label: str, value: str) -> str:
    return f'<dl class="oe-infos"><dt>{label}</dt><dd>{value}</dd></dl>'


async def test_episode_count_giant_digits_returns_none():
    catalogue = _catalogue_from_page(_infos("Épisodes", GIANT))
    assert await catalogue.episode_count() is None


async def test_chapter_count_giant_digits_returns_none():
    catalogue = _catalogue_from_page(_infos("Chapitres", GIANT))
    with pytest.warns(DeprecationWarning, match="chapter_count is deprecated"):
        assert await catalogue.chapter_count() is None


async def test_episode_count_bounded_at_nine_digits():
    assert (
        await _catalogue_from_page(_infos("Épisodes", "999999999")).episode_count()
        == 999999999
    )
    assert (
        await _catalogue_from_page(_infos("Épisodes", "1000000000")).episode_count()
        is None
    )


def _episode(season_name: str) -> Episode:
    return Episode(
        Languages({"vostfr": Players(["https://a.test/1"])}),
        series_name="Test",
        season_name=season_name,
    )


def test_season_number_giant_digits_falls_back_to_zero():
    episode = _episode(f"Saison {GIANT}")
    assert episode.season_number == 0
    assert episode.short_name == "Test S00E01"


def test_season_number_bounded_at_nine_digits():
    assert _episode("Saison 999999999").season_number == 999999999
    assert _episode("Saison 1000000000").season_number == 0


# Quadratic parsing family.

LIMIT_S = 1.0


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


# Quadratic/cubic regex family.

LIMIT_S_REGEX_TRAPS = 5.0  # Windows CI runners are slow; quadratic traps take minutes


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
    assert elapsed < LIMIT_S_REGEX_TRAPS


async def test_news_trap_is_linear():
    catalogue, client = _catalogue("Actualité a> b " * 4000)
    try:
        start = time.perf_counter()
        result = await catalogue.news()
        elapsed = time.perf_counter() - start
    finally:
        await client.aclose()
    assert result == ""
    assert elapsed < LIMIT_S_REGEX_TRAPS


async def test_correspondence_trap_is_linear():
    catalogue, client = _catalogue("Correspondance : </strong> x " * 4000)
    try:
        start = time.perf_counter()
        result = await catalogue.correspondence()
        elapsed = time.perf_counter() - start
    finally:
        await client.aclose()
    assert result == ""
    assert elapsed < LIMIT_S_REGEX_TRAPS


def test_clean_html_trap_is_linear():
    value = "<x " * 40000
    start = time.perf_counter()
    result = clean_html(value)
    elapsed = time.perf_counter() - start
    assert result == value.strip()
    assert elapsed < LIMIT_S_REGEX_TRAPS


async def test_flag_trap_is_linear():
    start = time.perf_counter()
    lang_ids = await _season_lang_ids('src="flag_fr.png"><span>x</span> ' * 4000)
    elapsed = time.perf_counter() - start
    assert lang_ids == ["vostfr"]
    assert elapsed < LIMIT_S_REGEX_TRAPS


# Deep JSON must surface as LinkError.

DEEP = "[" * 20_000 + "]" * 20_000
TRAPPED = f'<script data-source="bdd">var eps1={DEEP};var epsJeton="t";</script>'
VALID = '<script data-source="bdd">var eps1=["lien:101"];var epsJeton="t";</script>'


def test_parse_page_deep_eps_raises_link_error():
    with pytest.raises(LinkError):
        parse_page(TRAPPED)


@pytest.mark.asyncio
async def test_deep_api_payload_raises_link_error():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, text='{"u":' + DEEP + "}")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        resolver = LinkResolver(client, "https://example.test/saison1/vostfr/")
        resolver.data = parse_page(VALID)
        with pytest.raises(LinkError):
            await resolver.resolve("lien:101")
    assert calls == 1


@pytest.mark.asyncio
async def test_season_isolates_trapped_language():
    def handler(request):
        if request.url.path.endswith("/vf/"):
            return httpx.Response(200, text=TRAPPED)
        if request.url.path.endswith("/vostfr/"):
            return httpx.Response(200, text=VALID)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        season = Season("https://example.test/catalogue/test/saison1/", client=client)
        pages = await season.get_all_pages()
    assert [page.lang_id for page in pages] == ["vostfr"]


# JS views must not amplify memory ~35x.

MIB = 1024 * 1024
# Before: ~34.8 MiB peak for a 1 MiB page. The bound leaves generous
# margin over the span-based peak (a few MiB) while still refusing
# anything close to the old amplification.
PEAK_LIMIT = 12 * MIB


def _peak(callable_):
    tracemalloc.start()
    try:
        result = callable_()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return result, peak


def test_page_views_peak_is_bounded():
    # Template filler exercises per-character blanking: merged spans
    # must keep it one span, not one entry per character.
    page = (
        "<script>var s=`" + "a" * MIB + "`;"
        "panneauAnime('Name','/catalogue/name/');</script>"
    )
    (clean, masked), peak = _peak(lambda: page_js_views(page))
    assert peak < PEAK_LIMIT
    assert len(clean) == len(masked) == len(page)
    assert "panneauAnime" in masked
    assert "'Name'" in clean
    assert "'Name'" not in masked


def test_js_views_peak_is_bounded_with_many_tiny_strings():
    # Adversarial span density: one blanked character per 4-char
    # statement, ~262k spans on a 1 MiB source. Span storage and the
    # chunked rebuild must stay bounded, not one piece object per span
    # retained to the end.
    source = "'a';" * (MIB // 4)
    (clean, masked), peak = _peak(lambda: _js_views(source))
    assert peak < PEAK_LIMIT
    assert clean == source
    assert masked == "' ';" * (MIB // 4)


def test_js_views_semantics_and_offsets_preserved():
    source = (
        "var a='x y'; // fake eps1\n"
        "var b=`t ${'u'} v`; /* block\ncomment */ "
        "var r=/a\\/b/; panneauAnime('N','/l/');"
    )
    clean, masked = _js_views(source)
    assert len(clean) == len(masked) == len(source)
    # Newlines survive at the same offsets in both views.
    for view in (clean, masked):
        assert [i for i, c in enumerate(view) if c == "\n"] == [
            i for i, c in enumerate(source) if c == "\n"
        ]
    # Comments blanked in both views; values readable on clean.
    assert "fake" not in clean and "fake" not in masked
    assert "block" not in clean and "comment" not in clean
    assert "'x y'" in clean and "`t ${'u'} v`" in clean
    assert "/a\\/b/" in clean
    # String/template/regex contents masked, delimiters and the
    # interpolation code kept; the real call stays visible.
    assert "'   '" in masked
    assert "`  ${' '}  `" in masked
    assert "/    /" in masked
    assert masked.index("panneauAnime") == source.index("panneauAnime")
    assert "'N'" in clean and "'N'" not in masked


def test_js_views_keep_non_ascii_and_surrogate_offsets():
    source = "var a='é\U0001f600\ud800'; var b=1;"
    clean, masked = _js_views(source)
    assert clean == source
    assert len(masked) == len(source)
    assert masked == "var a='   '; var b=1;"


def test_unterminated_comment_semantics_preserved():
    with pytest.raises(LinkError):
        _js_views("var a=1; /* open")
    clean, masked = page_js_views(
        "<script>var a=1; /* open panneauAnime('F','/f/')</script>"
    )
    assert "panneauAnime" not in clean
    assert "panneauAnime" not in masked


def test_page_fake_panneau_markers_stay_invisible():
    page = (
        "<p>panneauAnime('page','/page/')</p>"
        "<script>// panneauAnime('comment','/comment/')\n"
        "var s=\"panneauAnime('string','/string/')\";"
        "panneauAnime('Real','/catalogue/real/');</script>"
    )
    clean, masked = page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert masked.count("panneauAnime") == 1
    real = page.rindex("panneauAnime")
    assert masked.index("panneauAnime") == real
    assert clean[real:].startswith("panneauAnime('Real','/catalogue/real/')")


def test_parse_page_fake_eps_markers_stay_invisible():
    html = (
        '<script data-source="bdd">'
        'var fake = \'var eps1 = ["lien:99"]; var epsJeton = "fake";\';'
        '// var eps2 = ["lien:98"];\n'
        'var epsJeton = "tok"; var eps1 = ["lien:1"];'
        "</script>"
    )
    data = parse_page(html)
    assert data.token == "tok"
    assert data.players == {1: ["lien:1"]}


# Episode merge must stay linear.

LIMIT_S_EPISODE_MERGE = 1.0


def _current(*names: str) -> list[tuple[str, Languages]]:
    return [
        (
            name,
            Languages({"vostfr": Players([f"https://example.test/old/{index}"])}),
        )
        for index, name in enumerate(names)
    ]


def _extend(
    current: list[tuple[str, Languages]], *names: str
) -> list[tuple[str, Languages]]:
    players = [
        Players([f"https://example.test/new/{index}"]) for index in range(len(names))
    ]
    return Season._extend_episodes(
        current, (SeasonLangPage("vf"), list(names), players)
    )


def _snapshot(
    episodes: list[tuple[str, Languages]],
) -> list[tuple[str, dict[LangId, list[str]]]]:
    return [
        (name, {lang: list(players) for lang, players in languages.items()})
        for name, languages in episodes
    ]


def test_merge_preserves_order_and_never_rematches_passed_names() -> None:
    merged = _extend(_current("A", "B", "C", "D"), "X", "C", "Y", "A")

    assert _snapshot(merged) == [
        ("X", {"vf": ["https://example.test/new/0"]}),
        ("A", {"vostfr": ["https://example.test/old/0"]}),
        ("B", {"vostfr": ["https://example.test/old/1"]}),
        (
            "C",
            {
                "vostfr": ["https://example.test/old/2"],
                "vf": ["https://example.test/new/1"],
            },
        ),
        ("Y", {"vf": ["https://example.test/new/2"]}),
        ("A", {"vf": ["https://example.test/new/3"]}),
        ("D", {"vostfr": ["https://example.test/old/3"]}),
    ]


def test_merge_consumes_duplicate_current_names_in_order() -> None:
    merged = _extend(_current("A", "B", "A", "A"), "A", "A", "B", "A")

    assert _snapshot(merged) == [
        (
            "A",
            {
                "vostfr": ["https://example.test/old/0"],
                "vf": ["https://example.test/new/0"],
            },
        ),
        ("B", {"vostfr": ["https://example.test/old/1"]}),
        (
            "A",
            {
                "vostfr": ["https://example.test/old/2"],
                "vf": ["https://example.test/new/1"],
            },
        ),
        ("B", {"vf": ["https://example.test/new/2"]}),
        (
            "A",
            {
                "vostfr": ["https://example.test/old/3"],
                "vf": ["https://example.test/new/3"],
            },
        ),
    ]


def test_merge_appends_duplicate_new_names_beyond_current_ones() -> None:
    merged = _extend(_current("A"), "A", "A")

    assert _snapshot(merged) == [
        (
            "A",
            {
                "vostfr": ["https://example.test/old/0"],
                "vf": ["https://example.test/new/0"],
            },
        ),
        ("A", {"vf": ["https://example.test/new/1"]}),
    ]


def test_merge_with_empty_side_keeps_the_other_order() -> None:
    assert [name for name, _ in _extend([], "B", "A", "B")] == ["B", "A", "B"]
    assert _snapshot(_extend(_current("A", "B"))) == [
        ("A", {"vostfr": ["https://example.test/old/0"]}),
        ("B", {"vostfr": ["https://example.test/old/1"]}),
    ]


def test_merge_8000_unmatched_names_is_fast() -> None:
    current = [
        (f"old-{index}", Languages({"vostfr": Players()})) for index in range(8000)
    ]
    names = [f"new-{index}" for index in range(8000)]
    players = [Players()] * 8000

    start = time.perf_counter()
    merged = Season._extend_episodes(current, (SeasonLangPage("vf"), names, players))
    elapsed = time.perf_counter() - start

    assert [name for name, _ in merged] == names + [
        f"old-{index}" for index in range(8000)
    ]
    assert elapsed < LIMIT_S_EPISODE_MERGE, f"merge took {elapsed:.3f}s"


# Unbounded parsing collections.

MAX_CARDS = 500
MAX_PANNEAU = 500
MAX_CARD_TYPES = 16


def _cards_html(count: int) -> str:
    return "".join(
        f'<div class="as-carte" data-url="/catalogue/card{i}/" '
        f'data-nom="Card {i}"></div>'
        for i in range(count)
    )


def _parse_cards(html: str) -> _CatalogueCardParser:
    parser = _CatalogueCardParser()
    parser.feed(html)
    return parser


def _truncation_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if "truncat" in record.getMessage()
    ]


def test_catalogue_cards_are_capped_per_page(caplog):
    with caplog.at_level(logging.WARNING):
        parser = _parse_cards(_cards_html(MAX_CARDS + 100))

    assert len(parser.cards) == MAX_CARDS
    assert parser.cards[0]["name"] == "Card 0"
    assert parser.cards[-1]["name"] == f"Card {MAX_CARDS - 1}"
    warnings = _truncation_warnings(caplog)
    assert len(warnings) == 1
    assert str(MAX_CARDS) in warnings[0]


def test_catalogue_cards_at_the_cap_do_not_warn(caplog):
    with caplog.at_level(logging.WARNING):
        parser = _parse_cards(_cards_html(MAX_CARDS))

    assert len(parser.cards) == MAX_CARDS
    assert _truncation_warnings(caplog) == []


def test_card_types_are_capped(caplog):
    badges = "".join(
        f'<span class="as-badge">Type{i}</span>' for i in range(MAX_CARD_TYPES + 24)
    )
    html = (
        '<div class="as-carte" data-url="/catalogue/one/" data-nom="One">'
        f"{badges}</div>"
    )

    with caplog.at_level(logging.WARNING):
        parser = _parse_cards(html)

    assert parser.cards[0]["types"] == [f"Type{i}" for i in range(MAX_CARD_TYPES)]
    assert len(_truncation_warnings(caplog)) == 1


async def _seasons(count: int) -> list[Season]:
    calls = "".join(
        f'panneauAnime("Saison {i}", "saison{i}/vostfr");' for i in range(count)
    )
    page = f"<script>{calls}</script>"
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=page))
    async with httpx.AsyncClient(transport=transport) as client:
        catalogue = Catalogue("https://example.test/catalogue/one/", client=client)
        return await catalogue.seasons()


async def test_panneau_seasons_are_capped(caplog):
    with caplog.at_level(logging.WARNING):
        seasons = await _seasons(MAX_PANNEAU + 100)

    assert len(seasons) == MAX_PANNEAU
    assert seasons[0].name == "Saison 0"
    assert seasons[-1].name == f"Saison {MAX_PANNEAU - 1}"
    warnings = _truncation_warnings(caplog)
    assert len(warnings) == 1
    assert str(MAX_PANNEAU) in warnings[0]


async def test_panneau_seasons_at_the_cap_do_not_warn(caplog):
    with caplog.at_level(logging.WARNING):
        seasons = await _seasons(MAX_PANNEAU)

    assert len(seasons) == MAX_PANNEAU
    assert _truncation_warnings(caplog) == []


def _names(calls: str, rows: int) -> list[str]:
    html = f"<script>resetListe();\n\t{calls}\n}}</script>"
    season = Season(
        "https://example.test/catalogue/test/saison1/",
        name="saison1",
        series_name="test",
        client=httpx.AsyncClient(),
    )
    page = SeasonLangPage(lang_id="vostfr", html=html)
    return season._get_episodes_names(
        page, number_of_episodes=rows, number_of_episodes_max=rows
    )


def test_episode_names_stop_at_rows_plus_one_and_count_the_excess(caplog):
    calls = "".join(f'newSPF("Special {i}");' for i in range(10))

    with caplog.at_level(logging.WARNING):
        names = _names(calls, rows=2)

    assert names == ["Special 0", "Special 1", "Special 2"]
    warnings = _truncation_warnings(caplog)
    assert len(warnings) == 1
    assert "10" in warnings[0]
    assert "2 player rows" in warnings[0]


def test_episode_names_at_rows_plus_one_do_not_warn(caplog):
    calls = "".join(f'newSPF("Special {i}");' for i in range(3))

    with caplog.at_level(logging.WARNING):
        names = _names(calls, rows=2)

    assert names == ["Special 0", "Special 1", "Special 2"]
    assert _truncation_warnings(caplog) == []


def test_excess_episode_names_are_not_constructed_or_validated(caplog):
    # newSPF(3) would raise if parsed; past rows + 1 it is only counted.
    calls = 'newSPF("Special 0");newSPF("Special 1");newSPF(3);'

    with caplog.at_level(logging.WARNING):
        names = _names(calls, rows=1)

    assert names == ["Special 0", "Special 1"]
    warnings = _truncation_warnings(caplog)
    assert len(warnings) == 1
    assert "3" in warnings[0]


def test_names_after_finir_liste_are_not_counted_as_excess(caplog):
    calls = (
        'newSPF("Special 0");newSPF("Special 1");'
        'finirListe(2);newSPF("Special 2");newSPF("Special 3");'
    )

    with caplog.at_level(logging.WARNING):
        names = _names(calls, rows=1)

    assert names == ["Special 0", "Special 1"]
    assert _truncation_warnings(caplog) == []


# Unbounded episode/player counts.

_URL = '"https://e.test/v"'


def _html(script: str) -> str:
    return f'<script data-source="bdd">{script}</script>'


def _episodes(count: int) -> str:
    return "".join(f"var eps{i}=[{_URL}];" for i in range(1, count + 1))


def _refs(count: int, quote: str = '"') -> str:
    return ",".join([f"{quote}https://e.test/v{quote}"] * count)


def test_exactly_64_players_accepted():
    # epsN is a player, not an episode: real pages declare 3-4.
    data = parse_page(_html(_episodes(64)))
    assert len(data.players) == 64
    assert data.players[1] == ["https://e.test/v"]
    assert data.players[64] == ["https://e.test/v"]


def test_65_players_refused():
    with pytest.raises(LinkError, match=r"Too many players.*64"):
        parse_page(_html(_episodes(65)))


def test_duplicate_player_at_cap_still_overwrites():
    # The cap bounds distinct players (the dict that is built and
    # merged), so redeclaring an existing epsN at the cap keeps the
    # previous last-wins behaviour instead of being refused.
    script = _episodes(64) + 'var eps1=["https://e.test/other"];'
    data = parse_page(_html(script))
    assert len(data.players) == 64
    assert data.players[1] == ["https://e.test/other"]


def test_long_season_player_arrays_accepted():
    # Regression (23 Dec 2026): each epsN array holds one reference
    # per episode, so its length is the season's episode count.
    # Bleach saison 1 is 3 players x 366 episodes on the real site;
    # a 64-ref cap rejected every season over 64 episodes.
    script = "".join(f"var eps{i}=[{_refs(366)}];" for i in (1, 2, 3))
    data = parse_page(_html(script))
    assert sorted(len(refs) for refs in data.players.values()) == [366] * 3


def test_exactly_10000_episodes_per_player_accepted():
    data = parse_page(_html(f"var eps1=[{_refs(10_000)}];"))
    assert data.players == {1: ["https://e.test/v"] * 10_000}


def test_10001_episodes_per_player_refused():
    with pytest.raises(LinkError, match=r"Too many episodes.*10000"):
        parse_page(_html(f"var eps1=[{_refs(10_001)}];"))


def test_refs_cap_checked_before_json_construction():
    # Single-quoted refs are invalid JSON for raw_decode: getting the
    # cap error (not the syntax error) proves the count is checked
    # on the masked view before the list is built.
    with pytest.raises(LinkError, match=r"Too many episodes.*10000"):
        parse_page(_html(f"var eps1=[{_refs(10_001, quote=chr(39))}];"))


def test_refs_cap_not_bypassed_by_nested_first_element():
    # A nested first element must not hide the commas after it from
    # the pre-check (counting only up to the first ']' would miss
    # them and raw_decode would build the whole list first).
    with pytest.raises(LinkError, match=r"Too many episodes.*10000"):
        parse_page(_html(f"var eps1=[[],{_refs(10_001)}];"))


# Giant integers in HTML must not crash int().

GIANT_INTEGER_DIGITS = "9" * 5000


def _pagination_html(*pages: str) -> str:
    links = "".join(
        f'<a href="/catalogue/?search=test&amp;page={page}">{page}</a>'
        for page in pages
    )
    return f'<div id="list_pagination">{links}</div>'


def test_giant_pagination_page_ignored_with_warning(caplog):
    html = _pagination_html("2", GIANT_INTEGER_DIGITS)
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
        assert AnimeSama._last_search_page(html) == 2
    assert "ignoring" in caplog.text


def test_pagination_page_with_giant_leading_zeros():
    assert AnimeSama._last_search_page(_pagination_html("0" * 5000 + "3")) == 3


def test_giant_eps_index_raises_link_error():
    html = (
        '<script data-source="bdd">'
        f'var eps{GIANT_INTEGER_DIGITS} = ["https://example.test/v"];'
        "</script>"
    )
    with pytest.raises(LinkError):
        parse_page(html)


def test_eps_index_with_giant_leading_zeros():
    html = (
        '<script data-source="bdd">'
        f'var eps{"0" * 5000}1 = ["https://example.test/v"];'
        "</script>"
    )
    assert parse_page(html).players == {1: ["https://example.test/v"]}


# Deep-JSON cache and card cap counting seen cards.

MAX_CARDS_SEEN = 500


def test_deeply_nested_json_cache_is_ignored(tmp_path: Path) -> None:
    cache = tmp_path / "last_site_url.json"
    depth = 400_000
    cache.write_bytes(b"[" * depth + b"]" * depth)
    assert cache.stat().st_size < 1024 * 1024

    assert _read_cached_site_url(cache) is None


def _valid_cards(count: int) -> str:
    return "".join(
        f'<div class="as-carte" data-url="/catalogue/card{i}/" '
        f'data-nom="Card {i}"></div>'
        for i in range(count)
    )


def _invalid_cards(count: int) -> str:
    return '<div class="as-carte"></div>' * count


def _parse(html: str, caplog: pytest.LogCaptureFixture) -> _CatalogueCardParser:
    parser = _CatalogueCardParser()
    with caplog.at_level(logging.WARNING):
        parser.feed(html)
    return parser


def _warnings(caplog: pytest.LogCaptureFixture, needle: str) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if needle in record.getMessage()
    ]


def test_invalid_cards_count_toward_the_cap_and_warn_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    parser = _parse(_invalid_cards(MAX_CARDS_SEEN + 100), caplog)

    assert parser.cards == []
    assert len(_warnings(caplog, "Skipping catalogue card")) == 1
    truncation = _warnings(caplog, "truncated")
    assert len(truncation) == 1
    assert str(MAX_CARDS_SEEN) in truncation[0]


def test_invalid_cards_at_the_cap_do_not_truncate(
    caplog: pytest.LogCaptureFixture,
) -> None:
    parser = _parse(_invalid_cards(MAX_CARDS_SEEN), caplog)

    assert parser.cards == []
    assert len(_warnings(caplog, "Skipping catalogue card")) == 1
    assert _warnings(caplog, "truncated") == []


def test_seen_cards_bound_the_kept_cards(caplog: pytest.LogCaptureFixture) -> None:
    # 250 invalid cards consume half the budget: only the first 250
    # valid cards after them are kept, the rest are truncated.
    parser = _parse(_invalid_cards(250) + _valid_cards(300), caplog)

    assert [card["name"] for card in parser.cards] == [f"Card {i}" for i in range(250)]
    assert len(_warnings(caplog, "Skipping catalogue card")) == 1
    assert len(_warnings(caplog, "truncated")) == 1


def test_valid_card_truncation_contract_is_preserved(
    caplog: pytest.LogCaptureFixture,
) -> None:
    parser = _parse(_valid_cards(MAX_CARDS_SEEN + 100), caplog)

    assert len(parser.cards) == MAX_CARDS_SEEN
    assert parser.cards[0]["name"] == "Card 0"
    assert parser.cards[-1]["name"] == f"Card {MAX_CARDS_SEEN - 1}"
    assert _warnings(caplog, "Skipping catalogue card") == []
    assert len(_warnings(caplog, "truncated")) == 1
