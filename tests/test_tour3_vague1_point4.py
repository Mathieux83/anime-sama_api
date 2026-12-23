"""Tour 3 vague 1 point 4: find_site_url refuses https->http downgrades.

A same-host downgrade (HTTP redirect or provider/transfer link) would
send the next request -- cookies/token included -- in cleartext and
poison the on-disk cache with an http origin. It is refused before any
http request is issued, on the provider chain and on cached-URL
revalidation alike. A cross-host http target stays allowed: only a
host already reached over https is a downgrade.
"""

import json

import httpx
import pytest

from anime_sama_api.top_level import find_site_url
from tests.helpers import make_sleep_recorder

HOMEPAGE = (
    "<html><head><title>Anime-Sama</title></head>"
    '<body><a href="/catalogue/">Catalogue</a></body></html>'
)


def _link(url: str) -> str:
    return f'<a href="{url}">Acceder a Anime-Sama</a>'


# A route is (match, status, payload): match is space-separated
# key:value httpx.URL attributes (scheme/host/path); payload is the
# Location for a 302, else the body. First match wins; no match
# serves HOMEPAGE.
def _handler(routes, requests):
    def handler(request):
        requests.append(request)
        for match, status, payload in routes:
            tokens = (token.split(":", 1) for token in match.split())
            if all(getattr(request.url, key) == value for key, value in tokens):
                if status == 302:
                    return httpx.Response(302, headers={"Location": payload})
                return httpx.Response(status, text=payload)
        return httpx.Response(200, text=HOMEPAGE)

    return handler


async def _find(routes, cache_path, requests):
    _delays, fake_sleep = make_sleep_recorder()
    transport = httpx.MockTransport(_handler(routes, requests))
    async with httpx.AsyncClient(transport=transport) as client:
        return await find_site_url(client, cache_path=cache_path, sleep=fake_sleep)


# (routes, cached_url, expected_url, expected_requests,
# expected_cache_url): a refused downgrade expects url None, no
# cleartext request, and the cache absent or byte-identical.
CASES = [
    ([("scheme:https", 302, "http://anime-sama.pw:8080/")], None, None, None, None),
    ([("scheme:https", 200, _link("http://anime-sama.pw/"))], None, None, None, None),
    (
        [
            ("host:anime-sama.pw", 200, _link("https://anime-sama.to/")),
            ("scheme:https", 302, "http://anime-sama.to/transfert/"),
        ],
        None,
        None,
        None,
        None,
    ),
    # https pw -> https to -> http pw: no single step downgrades the
    # host it leaves, but pw was already reached over https.
    (
        [
            ("host:anime-sama.pw scheme:https", 200, _link("https://anime-sama.to/")),
            ("host:anime-sama.to", 302, "http://anime-sama.pw/"),
        ],
        None,
        None,
        None,
        None,
    ),
    (
        [
            ("host:anime-sama.pw", 500, "provider down"),
            ("scheme:https", 302, "http://anime-sama.tv/"),
        ],
        "https://anime-sama.tv/",
        None,
        None,
        "https://anime-sama.tv/",
    ),
    ([("scheme:https", 302, "http://anime-sama.pw./")], None, None, None, None),
    (
        [("host:anime-sama.pw", 200, _link("http://anime-sama.tv/"))],
        None,
        "http://anime-sama.tv/",
        None,
        "http://anime-sama.tv/",
    ),
    (
        [("path:/", 302, "/accueil/")],
        None,
        "https://anime-sama.pw/",
        None,
        "https://anime-sama.pw/",
    ),
    (
        [
            ("path:/", 302, "https://anime-sama.pw/boucle/"),
            ("", 302, "https://anime-sama.pw/"),
        ],
        None,
        None,
        2,
        None,
    ),
]
CASE_IDS = [
    "provider-redirect-downgrade-same-host-refused",
    "provider-link-downgrade-same-host-refused",
    "intermediate-hop-downgrade-same-host-refused",
    "laundered-downgrade-back-to-https-host-refused",
    "cached-url-redirect-downgrade-same-host-refused",
    "trailing-dot-downgrade-same-host-refused",
    "cross-host-http-target-still-allowed",
    "relative-https-redirect-still-followed",
    "https-redirect-loop-returns-none",
]


@pytest.mark.parametrize(
    ("routes", "cached_url", "expected_url", "expected_requests", "expected_cache_url"),
    CASES,
    ids=CASE_IDS,
)
async def test_find_site_url_downgrade_cases(
    tmp_path, routes, cached_url, expected_url, expected_requests, expected_cache_url
):
    cache_path = tmp_path / "last_site_url.json"
    cache_before = None
    if cached_url is not None:
        cache_path.write_text(
            json.dumps({"url": cached_url, "resolved_at": "2026-12-19T12:00:00+00:00"}),
            encoding="utf-8",
        )
        cache_before = cache_path.read_text(encoding="utf-8")
    requests = []

    url = await _find(routes, cache_path, requests)

    assert url == expected_url
    if expected_url is None and expected_requests is None:
        # Refused downgrade: no http request was ever issued.
        assert [str(r.url) for r in requests if r.url.scheme == "http"] == []
    if expected_requests is not None:
        assert len(requests) == expected_requests
    if expected_cache_url is None:
        assert not cache_path.exists()
    elif cache_before is not None:
        # The cache is neither poisoned with the http origin nor rewritten.
        assert cache_path.read_text(encoding="utf-8") == cache_before
    else:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))["url"]
        assert cached == expected_cache_url
