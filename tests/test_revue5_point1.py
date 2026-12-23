"""Revue 5 point 1: UTS46 (non-transitional) host canonicalisation.

``canonical_host`` used the stdlib ``idna`` codec (IDNA 2003):
``ß.de`` collapsed onto ``ss.de`` (origin confusion) and the valid
A-label ``xn--zca.de`` -- what httpx sends for ``ß.de`` -- was
rejected. Hosts now go through UTS46 non-transitional processing
(the ``idna`` package, already pulled in by httpx): ``ß`` keeps its
own A-label, ``ﬁ`` maps to ``fi``, and an A-label is accepted only
when it is the canonical UTS46 encoding of its U-label. The tour 5
point 9 invalid hosts stay rejected, including alternative IPv4
forms spelled with UTS46-mapped characters (ideographic dot,
fullwidth digits), which the old codec silently rewrote.
"""

from urllib.parse import urlparse

import pytest

from anime_sama_api.site_http import host_key
from anime_sama_api.top_level import AnimeSama, _origin_key
from anime_sama_api.utils import canonical_host, parse_http_url


@pytest.mark.parametrize(
    ("hostname", "expected"),
    [
        ("ß.de", "xn--zca.de"),
        ("xn--zca.de", "xn--zca.de"),
        ("XN--ZCA.DE.", "xn--zca.de"),
        ("ß.de.", "xn--zca.de"),
        ("ss.de", "ss.de"),
        ("ﬁ.de", "fi.de"),
        ("münchen.de", "xn--mnchen-3ya.de"),
        ("xn--mnchen-3ya.de", "xn--mnchen-3ya.de"),
        ("anime-sama.pw", "anime-sama.pw"),
        ("localhost", "localhost"),
        ("example.test.", "example.test"),
        ("127.0.0.1", "127.0.0.1"),
        ("127.0.0.1.", "127.0.0.1"),
        ("::1", "::1"),
        ("2001:db8::1", "2001:db8::1"),
    ],
)
def test_canonical_host_uts46(hostname, expected):
    assert canonical_host(hostname) == expected


def test_sharp_s_is_not_ss():
    assert canonical_host("ß.de") != canonical_host("ss.de")


@pytest.mark.parametrize(
    "hostname",
    [
        # A-labels that are not the UTS46 encoding of their U-label:
        # ﬁ maps to fi, so its raw punycode is not a valid host, and
        # a snowman is not a valid U-label at all.
        "xn--jm6c.de",
        "xn--n3h.de",
        "☃.de",
        # Tour 5 point 9 invalid hosts stay invalid.
        "...",
        "_",
        "a_b.test",
        "%65xample.test",
        "a..b",
        "example.test..",
        "-bad.test",
        "bad-.test",
        "xn--.test",
        "127.1",
        "2130706433",
        "0x7f000001",
        "0177.0.0.1",
        "256.0.0.1",
        "1.2.3.4.5",
        "fe80::1%eth0",
        "a" * 64 + ".de",
        ".".join(["a" * 63] * 3 + ["a" * 62]),
        # Alternative IPv4 forms hidden behind UTS46 mapping.
        "127。1",
        "0177。0。0。1",
        "127.１",
        "0177.0.0.１",
        "0ｘ7f000001",
    ],
)
def test_canonical_host_rejects_invalid(hostname):
    assert canonical_host(hostname) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://ß.de/catalogue/x/",
        "https://xn--zca.de/catalogue/x/",
        "https://ﬁ.de/catalogue/x/",
        "https://münchen.de/catalogue/x/",
        "https://ss.de/catalogue/x/",
    ],
)
def test_parse_http_url_accepts_uts46_hosts(url):
    assert parse_http_url(url) is not None


@pytest.mark.parametrize(
    "url",
    [
        "https://xn--jm6c.de/catalogue/x/",
        "https://xn--n3h.de/catalogue/x/",
        "https://127。1/catalogue/x/",
        "https://.../catalogue/x/",
        "https://_/catalogue/x/",
    ],
)
def test_parse_http_url_rejects_invalid_hosts(url):
    assert parse_http_url(url) is None


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("https://ß.de/x", "https://xn--zca.de/x"),
        ("https://ﬁ.de/x", "https://fi.de/x"),
        ("https://münchen.de/x", "https://xn--mnchen-3ya.de/x"),
    ],
)
def test_host_key_and_origin_share_uts46_host(left, right):
    assert host_key(left) == host_key(right)
    assert host_key(left) is not None
    assert _origin_key(urlparse(left)) == _origin_key(urlparse(right))


def test_host_key_sharp_s_is_not_ss():
    assert host_key("https://ß.de/x") == "xn--zca.de"
    assert host_key("https://ß.de/x") != host_key("https://ss.de/x")


def card(data_url):
    return (
        f'<div class="as-carte" data-url="{data_url}" data-nom="X" '
        'data-img="https://images.test/x.jpg">'
        f'<a class="as-carte-lien" href="{data_url}">'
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


@pytest.mark.parametrize(
    ("site_url", "card_url"),
    [
        ("https://ß.de/", "https://xn--zca.de/catalogue/x/"),
        ("https://xn--zca.de/", "https://ß.de/catalogue/x/"),
    ],
)
def test_card_sharp_s_spellings_are_same_origin(site_url, card_url):
    found = list(AnimeSama(site_url)._yield_catalogues_from(card(card_url)))
    # Revue 5 point 5: page URLs canonicalise their origin once, so
    # both spellings yield the one canonical (punycode) URL.
    assert [item.url for item in found] == ["https://xn--zca.de/catalogue/x/"]


def test_card_sharp_s_is_not_same_origin_as_ss():
    html = card("https://ß.de/catalogue/x/")
    assert list(AnimeSama("https://ss.de/")._yield_catalogues_from(html)) == []
