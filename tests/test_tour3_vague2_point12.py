"""Tour 3 vague 2 point 12: host/origin normalisation (offline)."""

from datetime import datetime

import pytest

from anime_sama_api.episode import _sort_and_filter
from anime_sama_api.top_level import AnimeSama

NOW = datetime(2026, 12, 19, 18, 31)


def card(*, name, data_url, href=None, image="https://images.test/x.jpg"):
    href = href if href is not None else data_url
    return (
        f'<div class="as-carte" data-url="{data_url}" data-nom="{name}" '
        f'data-img="{image}">'
        f'<a class="as-carte-lien" href="{href}">'
        '<div class="as-carte-badges">'
        '<span class="as-badge">Anime</span>'
        '<span class="as-drapeau"><img title="VOSTFR"></span>'
        "</div>"
        '<div class="as-carte-texte">'
        f'<h3 class="as-carte-titre">{name}</h3>'
        '<div class="as-carte-info"><span>S1 Episode 12</span>'
        '<span class="as-carte-temps">19/12/2026 17:20</span></div>'
        "</div></a></div>"
    )


def catalogues(site_url, html):
    return list(AnimeSama(site_url)._yield_catalogues_from(html))


def releases(site_url, html):
    return list(AnimeSama(site_url)._yield_release_episodes_from(html, now=NOW))


def test_prefer_and_ban_hostnames_are_normalised():
    urls = ["https://c.test/1", "https://b.test/2", "https://a.test/3"]
    assert _sort_and_filter(urls, [" A.TEST "], [" B.Test "]) == [
        "https://a.test/3",
        "https://c.test/1",
    ]


@pytest.mark.parametrize(
    ("site_url", "card_url", "canonical_url"),
    [
        (
            "https://example.test/",
            "https://example.test:443/catalogue/x/",
            "https://example.test/catalogue/x/",
        ),
        (
            "http://example.test/",
            "http://example.test:80/catalogue/x/",
            "http://example.test/catalogue/x/",
        ),
        (
            "https://example.test:443/",
            "https://example.test/catalogue/x/",
            "https://example.test/catalogue/x/",
        ),
    ],
)
def test_search_card_with_default_port_is_same_origin(
    site_url, card_url, canonical_url
):
    found = catalogues(site_url, card(name="X", data_url=card_url))
    # Kept as same-origin; the catalogue URL is canonicalised
    # (revue 5 point 5), the explicit default port dropped.
    assert [item.url for item in found] == [canonical_url]


def test_new_episode_with_default_port_is_same_origin():
    href = "https://example.test:443/catalogue/x/saison1/vostfr/"
    found = releases(
        "https://example.test/",
        card(name="X", data_url="/catalogue/x/", href=href),
    )
    assert [item.page_url for item in found] == [href]


def test_non_default_port_is_still_cross_origin():
    html = card(
        name="X",
        data_url="https://example.test:8443/catalogue/x/",
        href="https://example.test:8443/catalogue/x/saison1/vostfr/",
    )
    assert catalogues("https://example.test/", html) == []
    assert releases("https://example.test/", html) == []


def test_search_root_relative_card_keeps_site_prefix_absolute_unchanged():
    html = card(name="Rel", data_url="/catalogue/rel/", image="/img/rel.jpg") + card(
        name="Abs", data_url="https://example.test/catalogue/abs/"
    )
    found = catalogues("https://example.test/prefix", html)
    assert [item.url for item in found] == [
        "https://example.test/prefix/catalogue/rel/",
        "https://example.test/catalogue/abs/",
    ]
    assert found[0].image_url == "https://example.test/prefix/img/rel.jpg"


def test_new_episode_root_relative_keeps_site_prefix_absolute_unchanged():
    html = card(
        name="Rel",
        data_url="/catalogue/rel/",
        href="/catalogue/rel/saison1/vostfr/",
    ) + card(
        name="Abs",
        data_url="/catalogue/abs/",
        href="https://example.test/catalogue/abs/saison1/vostfr/",
    )
    found = releases("https://example.test/prefix/", html)
    assert [item.page_url for item in found] == [
        "https://example.test/prefix/catalogue/rel/saison1/vostfr/",
        "https://example.test/catalogue/abs/saison1/vostfr/",
    ]


def test_root_relative_card_already_prefixed_is_not_doubled():
    found = catalogues(
        "https://example.test/prefix/",
        card(name="X", data_url="/prefix/catalogue/x/"),
    )
    assert [item.url for item in found] == ["https://example.test/prefix/catalogue/x/"]
