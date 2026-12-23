"""Tour 4 vague 2 point 13: unbounded parsing collections (audit).

A trapped page inside the 10 MiB body cap could make the parsers
build 40 000 catalogue cards, 40 000 panneauAnime season calls or
80 000 newSPF episode names. The contract is truncation with a
warning, like the existing 500-page pagination cap: the first
entries are kept, the excess is not constructed, and the truncation
is never silent. Episode names stop at player rows + 1 (the extra
name keeps the name/player mismatch detectable) while the excess
newSP/newSPF calls are still counted for the warning.
"""

import logging

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.season import Season, SeasonLangPage
from anime_sama_api.top_level import _CatalogueCardParser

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
