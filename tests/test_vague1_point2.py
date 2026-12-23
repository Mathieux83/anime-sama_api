"""Vague 1 point 2: trapped search cards and season links are skipped.

A card whose ``data-url`` is ``javascript:...`` made ``Catalogue``
raise ``ValueError`` and killed the whole search; a cross-origin card
was accepted as-is. In ``Catalogue.seasons()``, an absolute season
link was concatenated onto the catalogue URL, producing a nonsense
same-origin URL. Invalid / cross-origin cards and non-relative season
links must be skipped with a warning, keeping the valid entries.
"""

import logging

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.top_level import AnimeSama

SITE_URL = "https://example.test/"


def _card_html(url: str, name: str) -> str:
    return (
        f'<div class="as-carte" data-url="{url}" '
        f'data-nom="{name}" data-img="https://example.test/{name}.jpg">'
        f"<h3>{name}</h3></div>"
    )


@pytest.mark.asyncio
async def test_search_skips_invalid_and_cross_origin_cards(caplog):
    page = (
        "<html><body>"
        + _card_html("/catalogue/alpha/", "Alpha")
        + _card_html("javascript:alert(1)", "TrapJs")
        + _card_html("https://evil.test/catalogue/evil/", "TrapCross")
        + _card_html("//evil.test/catalogue/proto/", "TrapProto")
        + _card_html("https://example.test/catalogue/gamma/", "Gamma")
        + _card_html("/catalogue/beta/?page=2", "TrapQuery")
        + _card_html("catalogue/beta/", "Beta")
        + "</body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=page)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with caplog.at_level(logging.WARNING):
            results = await AnimeSama(SITE_URL, client=client).search("test")

    assert [catalogue.name for catalogue in results] == ["Alpha", "Gamma", "Beta"]
    assert [catalogue.url for catalogue in results] == [
        "https://example.test/catalogue/alpha/",
        "https://example.test/catalogue/gamma/",
        "https://example.test/catalogue/beta/",
    ]
    assert caplog.text.count("skipping") == 4


@pytest.mark.asyncio
async def test_seasons_skips_non_relative_links(caplog):
    page = (
        '<script>panneauAnime("Saison 1", "saison1/vostfr");'
        'panneauAnime("Piege absolu", "https://evil.test/saison9/vostfr");'
        'panneauAnime("Piege chemin", "/catalogue/other/saison9/vostfr");'
        'panneauAnime("Piege parent", "../other/saison9/vostfr");'
        'panneauAnime("Piege js", "javascript:alert(1)/vostfr");'
        'panneauAnime("Saison 2", "saison2/vf");</script>'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=page)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/", name="Alpha", client=client
        )
        with caplog.at_level(logging.WARNING):
            seasons = await catalogue.seasons()

    assert [(season.name, season.url) for season in seasons] == [
        ("Saison 1", "https://example.test/catalogue/alpha/saison1/"),
        ("Saison 2", "https://example.test/catalogue/alpha/saison2/"),
    ]
    assert caplog.text.count("skipping") == 4
