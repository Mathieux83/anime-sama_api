"""Vague 2 point 10: public URL validation was incomplete.

``AnimeSama(site_url)`` validated nothing (any string was kept, a
trailing slash appended even after a query/fragment), the
Catalogue/Season page validator accepted userinfo and ``.``/``..``
path segments, and the player ``validate_url`` accepted empty
userinfo, raw spaces/control characters, backslashes, dot segments,
bare (unbracketed) IPv6 hosts and out-of-range ports. All public
entry points now share one validator: absolute http(s) with a host,
no userinfo, no whitespace/control/backslash, no dot segments
(percent-encoded forms included), bracketed IPv6 only, valid port.
Page URLs additionally require a path without query/fragment, the
site URL refuses query/fragment, and player URLs keep query/fragment.
"""

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.link_resolver import LinkError, validate_url
from anime_sama_api.season import Season
from anime_sama_api.top_level import AnimeSama

# Refused by every public entry point, whatever its own extra rules.
SHARED_BAD_URLS = [
    "https://user:pass@example.test/catalogue/one-piece/",
    "https://user@example.test/catalogue/one-piece/",
    "https://@example.test/catalogue/one-piece/",
    "https://:pass@example.test/catalogue/one-piece/",
    "https://example.test/catalogue/../admin/",
    "https://example.test/catalogue/./one-piece/",
    "https://example.test/catalogue/%2e%2e/admin/",
    "https://example.test/catalogue/%2E/one-piece/",
    "https://example.test/catalogue/.%2e/admin/",
    "https://exa mple.test/catalogue/one-piece/",
    "https://example.test/catalogue/one piece/",
    "https://example.test/catalogue/\tone-piece/",
    "https://example.test/catalogue/\x01one-piece/",
    "https://example.test\\catalogue\\one-piece\\",
    "https://::1/catalogue/one-piece/",
    "https://2001:db8::1/catalogue/one-piece/",
    "https://example.test:99999/catalogue/one-piece/",
    "https://example.test:bad/catalogue/one-piece/",
]


@pytest.mark.parametrize("url", SHARED_BAD_URLS)
def test_shared_bad_urls_refused_everywhere(url: str) -> None:
    with pytest.raises(ValueError, match="Invalid AnimeSama site URL"):
        AnimeSama(url)
    with pytest.raises(ValueError, match="Invalid Catalogue URL"):
        Catalogue(url)
    with pytest.raises(ValueError, match="Invalid Season URL"):
        Season(url)
    with pytest.raises(LinkError, match="Invalid player URL"):
        validate_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "not-a-url",
        "/catalogue/",
        "ftp://example.test/",
        "https://example.test/?q=1",
        "https://example.test/#top",
        "https://example.test/prefix?q=1",
    ],
)
def test_anime_sama_rejects_invalid_site_url(url: str) -> None:
    with pytest.raises(ValueError, match="Invalid AnimeSama site URL"):
        AnimeSama(url)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.test", "https://example.test/"),
        ("https://example.test/", "https://example.test/"),
        ("https://[::1]:8443", "https://[::1]:8443/"),
        ("https://example.test/prefix", "https://example.test/prefix/"),
    ],
)
async def test_anime_sama_accepts_valid_site_url(url: str, expected: str) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    ) as client:
        assert AnimeSama(url, client=client).site_url == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://player.example.test/embed/123?token=abc&x=1#frag",
        "https://[::1]:8443/embed/123",
        "https://player.example.test/v1.2/embed..x/",
    ],
)
def test_validate_url_keeps_legitimate_player_urls(url: str) -> None:
    assert validate_url(url) == url


def test_validate_url_non_string_keeps_its_error() -> None:
    with pytest.raises(LinkError, match="must be a string"):
        validate_url(None)


async def test_page_url_accepts_bracketed_ipv6() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    ) as client:
        season = Season(
            "https://[::1]:8443/catalogue/one-piece/saison1/", client=client
        )
    assert season.site_url == "https://[::1]:8443/"
    assert season.name == "saison1"
