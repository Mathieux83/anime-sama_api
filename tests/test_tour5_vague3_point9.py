"""Tour 5 vague 3 point 9: coherent host canonicalisation (offline).

``_origin_key`` compared the raw ``hostname`` while ``host_key``
stripped the DNS root dot and applied IDNA, so a same-origin card
spelled ``example.test.`` was skipped as cross-origin. The shared
public-URL validation also accepted manifestly invalid hosts
(``...``, ``_``, percent-encoded, alternative IPv4 forms).

Decision: one canonical host everywhere -- lowercased, a single
trailing root dot dropped, Unicode labels IDNA-encoded (UTS46
non-transitional since revue 5 point 1) and then held to LDH labels;
canonical dotted-quad IPv4 only (alternative forms rejected, not
rewritten); bracketed IPv6 canonicalised compressed, zone IDs
rejected. Invalid hosts are rejected by ``parse_http_url`` (hence
site/page/player/image URLs) and match no origin.
"""

from datetime import datetime
from urllib.parse import urlparse

import pytest

from anime_sama_api.link_resolver import LinkError, validate_url
from anime_sama_api.site_http import host_key
from anime_sama_api.top_level import AnimeSama, _origin_key
from anime_sama_api.utils import parse_http_url

NOW = datetime(2026, 12, 23, 10, 38)


def card(*, data_url, href=None, image="https://images.test/x.jpg"):
    href = href if href is not None else data_url
    return (
        f'<div class="as-carte" data-url="{data_url}" data-nom="X" '
        f'data-img="{image}">'
        f'<a class="as-carte-lien" href="{href}">'
        '<div class="as-carte-badges">'
        '<span class="as-badge">Anime</span>'
        '<span class="as-drapeau"><img title="VOSTFR"></span>'
        "</div>"
        '<div class="as-carte-texte">'
        '<h3 class="as-carte-titre">X</h3>'
        '<div class="as-carte-info"><span>S1 Episode 12</span>'
        '<span class="as-carte-temps">23/12/2026 10:00</span></div>'
        "</div></a></div>"
    )


def catalogues(site_url, html):
    return list(AnimeSama(site_url)._yield_catalogues_from(html))


def releases(site_url, html):
    return list(AnimeSama(site_url)._yield_release_episodes_from(html, now=NOW))


@pytest.mark.parametrize(
    ("site_url", "card_url", "canonical_url"),
    [
        (
            "https://example.test/",
            "https://example.test./catalogue/x/",
            "https://example.test/catalogue/x/",
        ),
        (
            "https://example.test./",
            "https://example.test/catalogue/x/",
            "https://example.test/catalogue/x/",
        ),
        (
            "https://EXAMPLE.test/",
            "https://example.test.:443/catalogue/x/",
            "https://example.test/catalogue/x/",
        ),
        (
            "https://anime-sama.pw/",
            "https://anime-sama.pw./catalogue/x/",
            "https://anime-sama.pw/catalogue/x/",
        ),
    ],
)
def test_search_card_trailing_dot_is_same_origin(site_url, card_url, canonical_url):
    found = catalogues(site_url, card(data_url=card_url))
    # The card is kept as same-origin, and the catalogue URL itself
    # is canonicalised (revue 5 point 5), not kept as spelled.
    assert [item.url for item in found] == [canonical_url]


def test_new_episode_trailing_dot_is_same_origin():
    href = "https://example.test./catalogue/x/saison1/vostfr/"
    found = releases(
        "https://example.test/",
        card(data_url="/catalogue/x/", href=href),
    )
    assert [item.page_url for item in found] == [href]


@pytest.mark.parametrize(
    "card_url",
    [
        "https://other.test./catalogue/x/",
        "https://sub.example.test./catalogue/x/",
        "https://example.test.:8443/catalogue/x/",
    ],
)
def test_trailing_dot_does_not_make_another_origin_same(card_url):
    html = card(
        data_url=card_url,
        href=card_url.replace("/catalogue/x/", "/catalogue/x/saison1/vostfr/"),
    )
    assert catalogues("https://example.test/", html) == []
    assert releases("https://example.test/", html) == []


@pytest.mark.parametrize(
    "url",
    [
        "https://.../catalogue/x/",
        "https://_/catalogue/x/",
        "https://%65xample.test/catalogue/x/",
        "https://example%2etest/catalogue/x/",
        "https://a..b/catalogue/x/",
        "https://example.test../catalogue/x/",
        "https://-bad.test/catalogue/x/",
        "https://bad-.test/catalogue/x/",
        "https://a_b.test/catalogue/x/",
        "https://xn--.test/catalogue/x/",
        # Alternative IPv4 forms: rejected, never rewritten.
        "https://127.1/catalogue/x/",
        "https://2130706433/catalogue/x/",
        "https://0x7f000001/catalogue/x/",
        "https://0177.0.0.1/catalogue/x/",
        "https://256.0.0.1/catalogue/x/",
        "https://1.2.3.4.5/catalogue/x/",
        # IPv6 zone IDs are not public hosts.
        "https://[fe80::1%25eth0]/catalogue/x/",
    ],
)
def test_public_url_rejects_invalid_hosts(url):
    assert parse_http_url(url) is None
    with pytest.raises(LinkError):
        validate_url(url)
    with pytest.raises(ValueError, match="Invalid"):
        AnimeSama(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://anime-sama.pw/catalogue/x/",
        "https://sub.anime-sama.pw:8443/catalogue/x/?a=1#frag",
        "https://example.test./catalogue/x/",
        "https://localhost:8000/catalogue/x/",
        "https://127.0.0.1/catalogue/x/",
        "https://127.0.0.1./catalogue/x/",
        "https://[::1]:8443/catalogue/x/",
        "https://[2001:db8::1]/catalogue/x/",
        "https://xn--mnchen-3ya.de/catalogue/x/",
        "https://münchen.de/catalogue/x/",
    ],
)
def test_public_url_keeps_legitimate_hosts(url):
    assert parse_http_url(url) is not None
    assert validate_url(url) == url


def test_search_card_with_invalid_image_host_is_skipped():
    html = card(data_url="/catalogue/x/", image="https://.../x.jpg")
    assert catalogues("https://example.test/", html) == []


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("https://EXAMPLE.test./x", "https://example.test/x"),
        ("https://münchen.de/x", "https://xn--mnchen-3ya.de/x"),
        ("https://127.0.0.1./x", "https://127.0.0.1/x"),
        ("https://[0:0:0:0:0:0:0:1]/x", "https://[::1]/x"),
        ("https://example.test:443/x", "https://example.test/x"),
    ],
)
def test_origin_and_host_key_share_one_canonical_host(left, right):
    assert host_key(left) == host_key(right)
    assert host_key(left) is not None
    assert _origin_key(urlparse(left)) == _origin_key(urlparse(right))


@pytest.mark.parametrize(
    "url",
    ["https://.../x", "https://_/x", "https://%65xample.test/x", "https://127.1/x"],
)
def test_invalid_host_matches_no_origin(url):
    assert host_key(url) is None
    assert _origin_key(urlparse(url)) is None


def test_resolved_origin_is_canonical_or_none():
    from anime_sama_api.top_level import _origin

    assert _origin("https://user@EXAMPLE.test.:8443/path") == (
        "https://example.test:8443/"
    )
    assert _origin("https://[0:0:0:0:0:0:0:1]/path") == "https://[::1]/"
    assert _origin("https://.../path") is None
    assert _origin("https://127.1/path") is None


def test_absurd_digit_label_is_rejected_not_crashing():
    assert parse_http_url(f"https://{'9' * 5000}.0.0.1/x") is None
    assert host_key(f"https://{'9' * 5000}/x") is None
