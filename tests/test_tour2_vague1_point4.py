"""Tour 2 vague 1 point 4: new_episodes card URLs are validated.

A homepage card whose episode link (``as-carte-lien`` href) was
``javascript:...`` or cross-origin was yielded as-is, and so was a
``data-img`` image URL of any scheme. The page URL must now resolve to
a public http(s) URL on the site origin; the image URL must resolve to
a public http(s) URL (the real homepage serves images cross-origin,
e.g. raw.githubusercontent.com, so no same-origin rule there). As with
search cards and unreadable homepage cards, an invalid card is skipped
with a warning and the valid cards are kept.
"""

import logging
from datetime import datetime

import httpx
import pytest

from anime_sama_api.top_level import AnimeSama

SITE_URL = "https://example.test/"
FROZEN_NOW = datetime(2026, 12, 19, 18, 31)
VALID_IMAGE = "https://raw.githubusercontent.com/Anime-Sama/IMG/img/alpha.jpg"


def _card(name, href, image=VALID_IMAGE):
    return (
        f'<div class="as-carte" data-url="/catalogue/{name.lower()}/" '
        f'data-nom="{name}" data-img="{image}">'
        f'<a class="as-carte-lien" href="{href}">'
        '<span class="as-badge">Anime</span>'
        '<span class="as-drapeau">'
        '<img src="flag.png" alt="VOSTFR" title="VOSTFR"></span>'
        f"<h3>{name}</h3>"
        '<div class="as-carte-info"><span>S1 Episode 1</span>'
        '<span class="as-carte-temps">19/12/2026 17:20</span>'
        "</div></a></div>"
    )


def _parse(html):
    api = AnimeSama(SITE_URL)
    return list(api._yield_release_episodes_from(html, now=FROZEN_NOW))


VALID_CARD = _card("Alpha", "/catalogue/alpha/saison1/vostfr/")


@pytest.mark.parametrize(
    "href",
    [
        "javascript:alert(1)",
        "data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==",
        "file:///etc/passwd",
        "https://evil.test/catalogue/evil/saison1/vostfr/",
        "//evil.test/catalogue/evil/saison1/vostfr/",
        "https://example.test@evil.test/catalogue/evil/",
        "http://example.test/catalogue/alpha/saison1/vostfr/",
        "https://example.test:badport/catalogue/alpha/",
        "\\\\evil.test\\catalogue\\evil\\",
    ],
)
def test_new_episodes_skips_invalid_or_cross_origin_page_url(href, caplog):
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
        episodes = _parse(_card("Trap", href) + VALID_CARD)

    assert [episode.series_name for episode in episodes] == ["Alpha"]
    assert episodes[0].page_url == (
        "https://example.test/catalogue/alpha/saison1/vostfr/"
    )
    assert "skipping" in caplog.text


@pytest.mark.parametrize(
    "image",
    [
        "javascript:alert(1)",
        "data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=",
        "file:///etc/passwd",
        "https://user:secret@cdn.test/alpha.jpg",
        "https://cdn.test/alpha .jpg",
    ],
)
def test_new_episodes_skips_invalid_image_url(image, caplog):
    trap = _card("Trap", "/catalogue/trap/saison1/vostfr/", image=image)
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
        episodes = _parse(trap + VALID_CARD)

    assert [episode.series_name for episode in episodes] == ["Alpha"]
    assert episodes[0].image_url == VALID_IMAGE
    assert "skipping" in caplog.text


@pytest.mark.parametrize(
    ("href", "image", "expected_page", "expected_image"),
    [
        (
            "https://example.test/catalogue/alpha/saison1/vostfr/",
            VALID_IMAGE,
            "https://example.test/catalogue/alpha/saison1/vostfr/",
            VALID_IMAGE,
        ),
        (
            "/catalogue/alpha/saison1/vostfr/",
            "/img/alpha.jpg",
            "https://example.test/catalogue/alpha/saison1/vostfr/",
            "https://example.test/img/alpha.jpg",
        ),
        (
            "catalogue/alpha/saison1/vostfr/",
            "//cdn.test/alpha.jpg",
            "https://example.test/catalogue/alpha/saison1/vostfr/",
            "https://cdn.test/alpha.jpg",
        ),
        (
            "/catalogue/alpha/saison1/vostfr/",
            "",
            "https://example.test/catalogue/alpha/saison1/vostfr/",
            "",
        ),
    ],
)
def test_new_episodes_keeps_valid_urls(href, image, expected_page, expected_image):
    episodes = _parse(_card("Alpha", href, image=image))

    assert [(episode.page_url, episode.image_url) for episode in episodes] == [
        (expected_page, expected_image)
    ]


@pytest.mark.asyncio
async def test_new_episodes_public_api_skips_trapped_cards(caplog):
    homepage = (
        "<!-- ajouts animes -->"
        + _card("TrapJs", "javascript:alert(1)")
        + _card(
            "TrapImg",
            "/catalogue/trapimg/saison1/vostfr/",
            image="javascript:alert(1)",
        )
        + VALID_CARD
    )

    def handler(request):
        return httpx.Response(200, text=homepage)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
            episodes = await AnimeSama(SITE_URL, client=client).new_episodes(
                now=FROZEN_NOW
            )

    assert [episode.series_name for episode in episodes] == ["Alpha"]
    assert caplog.text.count("skipping") == 2
