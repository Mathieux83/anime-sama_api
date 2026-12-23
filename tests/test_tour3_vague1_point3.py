"""Tour 3 vague 1 point 3: search image validated, page URL canonical.

A search card whose ``data-img`` was ``javascript:...`` (or any other
non-http(s) scheme) yielded a ``Catalogue`` carrying that value as
``image_url`` as-is, unlike ``new_episodes`` cards which already
validate their image. The search image must now resolve against the
site URL to a public http(s) URL (cross-origin CDN images stay
allowed, a missing image stays ``""``); an invalid one skips the card
with a warning, keeping the valid cards.

A homepage card href carrying a query string or fragment kept both in
``EpisodeRelease.page_url``. That pollutes the episode link and the
RSS guid built as ``page_url#language#episode``: tracking parameters
make the guid unstable and a fragment makes it ambiguous. The query
and fragment are now stripped, keeping the card.
"""

import logging
from datetime import datetime

import httpx
import pytest

from anime_sama_api.top_level import AnimeSama

SITE_URL = "https://example.test/"
FROZEN_NOW = datetime(2026, 12, 19, 18, 31)
VALID_IMAGE = "https://raw.githubusercontent.com/Anime-Sama/IMG/img/alpha.jpg"


def _search_card(name, image):
    return (
        f'<div class="as-carte" data-url="/catalogue/{name.lower()}/" '
        f'data-nom="{name}" data-img="{image}">'
        f"<h3>{name}</h3></div>"
    )


def _episode_card(name, href):
    return (
        f'<div class="as-carte" data-url="/catalogue/{name.lower()}/" '
        f'data-nom="{name}" data-img="{VALID_IMAGE}">'
        f'<a class="as-carte-lien" href="{href}">'
        '<span class="as-badge">Anime</span>'
        '<span class="as-drapeau">'
        '<img src="flag.png" alt="VOSTFR" title="VOSTFR"></span>'
        f"<h3>{name}</h3>"
        '<div class="as-carte-info"><span>S1 Episode 1</span>'
        '<span class="as-carte-temps">19/12/2026 17:20</span>'
        "</div></a></div>"
    )


VALID_SEARCH_CARD = _search_card("Alpha", VALID_IMAGE)


@pytest.mark.parametrize(
    "image",
    [
        "javascript:alert(1)",
        "data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=",
        "file:///etc/passwd",
        "https://user:secret@cdn.test/alpha.jpg",
        "https://cdn.test/alpha .jpg",
        "https://cdn.test:badport/alpha.jpg",
        "\\\\evil.test\\alpha.jpg",
    ],
)
def test_search_skips_card_with_invalid_image_url(image, caplog):
    api = AnimeSama(SITE_URL)
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
        catalogues = list(
            api._yield_catalogues_from(_search_card("Trap", image) + VALID_SEARCH_CARD)
        )

    assert [catalogue.name for catalogue in catalogues] == ["Alpha"]
    assert catalogues[0].image_url == VALID_IMAGE
    assert "skipping" in caplog.text


@pytest.mark.parametrize(
    ("image", "expected"),
    [
        (VALID_IMAGE, VALID_IMAGE),
        ("/img/alpha.jpg", "https://example.test/img/alpha.jpg"),
        ("img/alpha.jpg", "https://example.test/img/alpha.jpg"),
        ("//cdn.test/alpha.jpg", "https://cdn.test/alpha.jpg"),
        ("https://cdn.test/alpha.jpg?v=1", "https://cdn.test/alpha.jpg?v=1"),
        ("", ""),
    ],
)
def test_search_keeps_and_resolves_valid_image_url(image, expected):
    api = AnimeSama(SITE_URL)
    catalogues = list(api._yield_catalogues_from(_search_card("Alpha", image)))

    assert [catalogue.image_url for catalogue in catalogues] == [expected]


@pytest.mark.asyncio
async def test_search_public_api_skips_javascript_image_card(caplog):
    page = _search_card("Trap", "javascript:alert(1)") + VALID_SEARCH_CARD

    def handler(request):
        return httpx.Response(200, text=page)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
            results = await AnimeSama(SITE_URL, client=client).search("test")

    assert [catalogue.name for catalogue in results] == ["Alpha"]
    assert "skipping" in caplog.text


@pytest.mark.parametrize(
    "href",
    [
        "/catalogue/alpha/saison1/vostfr/?utm_source=home",
        "/catalogue/alpha/saison1/vostfr/#episode-1",
        "/catalogue/alpha/saison1/vostfr/?utm_source=home#episode-1",
        "https://example.test/catalogue/alpha/saison1/vostfr/?a=1&b=2#frag",
    ],
)
def test_new_episodes_strips_query_and_fragment_from_page_url(href):
    api = AnimeSama(SITE_URL)
    episodes = list(
        api._yield_release_episodes_from(_episode_card("Alpha", href), now=FROZEN_NOW)
    )

    assert [episode.page_url for episode in episodes] == [
        "https://example.test/catalogue/alpha/saison1/vostfr/"
    ]
    # The RSS guid is page_url#language#episode: it must stay stable
    # and unambiguous whatever tracking the homepage href carried.
    episode = episodes[0]
    guid = f"{episode.page_url}#{episode.language}#{episode.episode_name}"
    assert guid == (
        "https://example.test/catalogue/alpha/saison1/vostfr/#VOSTFR#S1 Episode 1"
    )


def test_new_episodes_query_variants_share_one_page_url():
    api = AnimeSama(SITE_URL)
    html = _episode_card(
        "Alpha", "/catalogue/alpha/saison1/vostfr/?utm_source=a"
    ) + _episode_card("Alpha", "/catalogue/alpha/saison1/vostfr/?utm_source=b#x")
    episodes = list(api._yield_release_episodes_from(html, now=FROZEN_NOW))

    assert [episode.page_url for episode in episodes] == [
        "https://example.test/catalogue/alpha/saison1/vostfr/",
        "https://example.test/catalogue/alpha/saison1/vostfr/",
    ]
