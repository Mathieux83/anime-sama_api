"""HTTP redirects, downgrades and bounded response bodies.

Covers refusal of https->http downgrades before any cleartext request,
adoption of cross-host redirect targets and final URLs, page-URL
adoption hygiene, final error status codes, and bounds on response
bodies (size cap, decompression memory, truncated or trailing
gzip/deflate streams, encoding layers) plus related identifier and
error-field bounds.
"""

import gc
import gzip
import json
import tracemalloc
import zlib
from datetime import datetime
from typing import cast

import httpx
import pytest

import anime_sama_api.link_resolver as link_resolver_module
from anime_sama_api import site_http
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.link_resolver import (
    LinkError,
    LinkResolver,
    RateLimitedError,
    parse_page,
)
from anime_sama_api.season import Season
from anime_sama_api.site_http import (
    SiteRequestError,
    error_for_response,
    get_with_retries,
    is_redirect_status,
)
from anime_sama_api.top_level import AnimeSama, find_site_url
from tests.helpers import make_sleep_recorder, recording_client

# --- No cleartext request on an https->http downgrade. ---

pytest_plugins = ("pytest_asyncio",)

CATALOGUE_HTML = '<script>panneauAnime("Saison 1", "saison1/vostfr");</script>'
BDD_HTML = (
    '<script data-source="bdd">var eps1 = ["lien:101"];'
    'var epsJeton = "fixture-token"; var epsOrdreFinal = true;</script>'
    "<script>resetListe();\n\tfinirListe(1);</script>"
)
SEARCH_CARD = (
    '<div class="as-carte" data-url="/catalogue/alpha/" '
    'data-nom="Alpha" data-img="/alpha.jpg"><h3>Alpha</h3></div>'
)
HOMEPAGE = (
    "<html><body><!-- ajouts animes -->"
    '<div class="as-carte" data-url="/catalogue/alpha/" data-nom="Alpha" '
    'data-img="/alpha.jpg">'
    '<a class="as-carte-lien" href="/catalogue/alpha/saison1/vostfr/">'
    '<span class="as-badge as-badge-anime">Anime</span>'
    '<img title="VOSTFR">'
    "<h3>Alpha</h3>"
    '<div class="as-carte-info"><span>S1 episode 3</span>'
    '<span class="as-carte-temps">Aujourd&#039;hui \u00b7 17:20</span></div>'
    "</a></div></body></html>"
)


def assert_no_cleartext(requested):
    assert [url for url in requested if url.startswith("http://")] == []


@pytest.mark.asyncio
async def test_catalogue_downgrade_refused_before_cleartext_request():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.scheme == "https":
            return httpx.Response(
                302, headers={"Location": "http://example.test/catalogue/alpha/"}
            )
        return httpx.Response(200, text=CATALOGUE_HTML)

    client, requested = recording_client(handler)
    async with client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/",
            client=client,
            sleep=fake_sleep,
        )
        with pytest.raises(SiteRequestError, match="downgrade"):
            await catalogue.page()
        # Not remembered as definitive: a second call retries, still
        # without ever issuing the cleartext request.
        with pytest.raises(SiteRequestError, match="downgrade"):
            await catalogue.page()

    assert catalogue.url == "https://example.test/catalogue/alpha/"
    assert requested == ["https://example.test/catalogue/alpha/"] * 2
    assert_no_cleartext(requested)


@pytest.mark.asyncio
async def test_catalogue_downgrade_trailing_dot_and_case_refused():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.scheme == "https":
            return httpx.Response(
                302,
                headers={"Location": "http://EXAMPLE.test./catalogue/alpha/"},
            )
        return httpx.Response(200, text=CATALOGUE_HTML)

    client, requested = recording_client(handler)
    async with client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/",
            client=client,
            sleep=fake_sleep,
        )
        with pytest.raises(SiteRequestError, match="downgrade"):
            await catalogue.page()

    assert requested == ["https://example.test/catalogue/alpha/"]
    assert_no_cleartext(requested)


@pytest.mark.asyncio
async def test_catalogue_laundered_downgrade_refused_before_cleartext():
    # https example -> https other -> http example: no single hop
    # downgrades its own host, but example was already reached over
    # https in this chain, so the http hop is refused up front.
    _delays, fake_sleep = make_sleep_recorder()
    locations = {
        "example.test": "https://other.example.test/catalogue/alpha/",
        "other.example.test": "http://example.test/catalogue/alpha/",
    }

    def handler(request):
        location = locations.get(request.url.host)
        if request.url.scheme == "https" and location is not None:
            return httpx.Response(302, headers={"Location": location})
        return httpx.Response(200, text=CATALOGUE_HTML)

    client, requested = recording_client(handler)
    async with client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/",
            client=client,
            sleep=fake_sleep,
        )
        with pytest.raises(SiteRequestError, match="downgrade"):
            await catalogue.page()

    assert requested == [
        "https://example.test/catalogue/alpha/",
        "https://other.example.test/catalogue/alpha/",
    ]
    assert_no_cleartext(requested)


@pytest.mark.asyncio
async def test_season_downgrade_refused_before_cleartext_request():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.scheme == "https" and request.url.path.endswith("/vostfr/"):
            return httpx.Response(
                302,
                headers={
                    "Location": "http://example.test/catalogue/alpha/saison1/vostfr/"
                },
            )
        if request.url.scheme == "http" and request.url.path.endswith("/vostfr/"):
            return httpx.Response(200, text=BDD_HTML)
        return httpx.Response(404)

    client, requested = recording_client(handler)
    async with client:
        season = Season(
            "https://example.test/catalogue/alpha/saison1/",
            client=client,
            sleep=fake_sleep,
        )
        with pytest.raises(SiteRequestError, match="downgrade"):
            await season.episodes()

    assert season.url == "https://example.test/catalogue/alpha/saison1/"
    assert "https://example.test/catalogue/alpha/saison1/vostfr/" in requested
    assert_no_cleartext(requested)


@pytest.mark.asyncio
async def test_search_downgrade_refused_before_cleartext_request():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.scheme == "https":
            return httpx.Response(
                302,
                headers={"Location": "http://example.test/catalogue/?search=alpha"},
            )
        return httpx.Response(200, text=f"<html><body>{SEARCH_CARD}</body></html>")

    client, requested = recording_client(handler)
    async with client:
        anime_sama = AnimeSama("https://example.test/", client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="downgrade"):
            await anime_sama.search("alpha")

    assert requested == ["https://example.test/catalogue/?search=alpha"]
    assert_no_cleartext(requested)


@pytest.mark.asyncio
async def test_homepage_downgrade_refused_before_cleartext_request():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.scheme == "https":
            return httpx.Response(302, headers={"Location": "http://example.test/"})
        return httpx.Response(200, text=HOMEPAGE)

    client, requested = recording_client(handler)
    async with client:
        anime_sama = AnimeSama("https://example.test/", client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="downgrade"):
            await anime_sama.new_episodes(now=datetime(2026, 12, 19, 18, 31))

    assert requested == ["https://example.test/"]
    assert_no_cleartext(requested)


@pytest.mark.asyncio
async def test_catalogue_cross_host_http_redirect_is_adopted():
    # A cross-host http target is a new origin, not a downgrade of a
    # known https host: followed and adopted, like find_site_url.
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.host == "old.example.test":
            return httpx.Response(
                302,
                headers={"Location": "http://new.example.test/catalogue/alpha/"},
            )
        return httpx.Response(200, text=CATALOGUE_HTML)

    client, requested = recording_client(handler)
    async with client:
        catalogue = Catalogue(
            "https://old.example.test/catalogue/alpha/",
            client=client,
            sleep=fake_sleep,
        )
        seasons = await catalogue.seasons()

    assert requested == [
        "https://old.example.test/catalogue/alpha/",
        "http://new.example.test/catalogue/alpha/",
    ]
    assert catalogue.url == "http://new.example.test/catalogue/alpha/"
    assert catalogue.site_url == "http://new.example.test/"
    assert [season.url for season in seasons] == [
        "http://new.example.test/catalogue/alpha/saison1/"
    ]


@pytest.mark.asyncio
async def test_search_cross_origin_https_redirect_resolves_cards():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.host == "old.example.test":
            return httpx.Response(
                302,
                headers={
                    "Location": "https://new.example.test/catalogue/?search=alpha"
                },
            )
        return httpx.Response(200, text=f"<html><body>{SEARCH_CARD}</body></html>")

    client, requested = recording_client(handler)
    async with client:
        anime_sama = AnimeSama(
            "https://old.example.test/", client=client, sleep=fake_sleep
        )
        results = await anime_sama.search("alpha")

    assert requested == [
        "https://old.example.test/catalogue/?search=alpha",
        "https://new.example.test/catalogue/?search=alpha",
    ]
    assert [catalogue.url for catalogue in results] == [
        "https://new.example.test/catalogue/alpha/"
    ]
    assert [catalogue.image_url for catalogue in results] == [
        "https://new.example.test/alpha.jpg"
    ]


@pytest.mark.asyncio
async def test_search_cross_host_http_redirect_resolves_cards_on_new_origin():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.host == "old.example.test":
            return httpx.Response(
                302,
                headers={"Location": "http://new.example.test/catalogue/?search=alpha"},
            )
        return httpx.Response(200, text=f"<html><body>{SEARCH_CARD}</body></html>")

    client, requested = recording_client(handler)
    async with client:
        anime_sama = AnimeSama(
            "https://old.example.test/", client=client, sleep=fake_sleep
        )
        results = await anime_sama.search("alpha")

    assert requested == [
        "https://old.example.test/catalogue/?search=alpha",
        "http://new.example.test/catalogue/?search=alpha",
    ]
    assert [catalogue.url for catalogue in results] == [
        "http://new.example.test/catalogue/alpha/"
    ]


@pytest.mark.asyncio
async def test_catalogue_redirect_chain_is_bounded():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        step = int(request.url.path.removeprefix("/catalogue/alpha").rstrip("/"))
        return httpx.Response(
            302,
            headers={"Location": f"https://example.test/catalogue/alpha{step + 1}/"},
        )

    client, requested = recording_client(handler)
    async with client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha0/",
            client=client,
            sleep=fake_sleep,
        )
        with pytest.raises(SiteRequestError, match="redirect loop"):
            await catalogue.page()

    # Initial request plus at most 20 followed hops, never retried.
    assert len(requested) == 21
    assert_no_cleartext(requested)


@pytest.mark.asyncio
async def test_find_site_url_cached_http_same_host_as_provider_refused(tmp_path):
    # The provider host was already reached over https during this
    # resolution, so revalidating a cached http origin on that same
    # host must not issue the cleartext request either.
    _delays, fake_sleep = make_sleep_recorder()
    cache_path = tmp_path / "last_site_url.json"
    cache_path.write_text(
        json.dumps({"url": "http://provider.test/", "resolved_at": "2026-12-23"}),
        encoding="utf-8",
    )

    def handler(request):
        if request.url.scheme == "https":
            return httpx.Response(500, text="provider down")
        return httpx.Response(
            200, text="<html><body>anime-sama catalogue</body></html>"
        )

    client, requested = recording_client(handler)
    async with client:
        url = await find_site_url(
            client,
            provider_url="https://provider.test/",
            cache_path=cache_path,
            sleep=fake_sleep,
        )

    assert url is None
    assert requested
    assert_no_cleartext(requested)


@pytest.mark.parametrize(
    "status,headers",
    [(302, {}), (300, {"Location": "https://new.example.test/catalogue/alpha/"})],
)
@pytest.mark.asyncio
async def test_catalogue_residual_3xx_is_not_followed(status, headers):
    # A 3xx httpx would not follow stays a caller-visible error,
    # exactly as before the hop-by-hop fetch.
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        return httpx.Response(status, headers=headers, text="redirect-body")

    client, requested = recording_client(handler)
    async with client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/",
            client=client,
            sleep=fake_sleep,
        )
        with pytest.raises(SiteRequestError, match=str(status)):
            await catalogue.page()

    assert requested == ["https://example.test/catalogue/alpha/"]


# --- find_site_url refuses https->http downgrades. ---

HOMEPAGE_FIND_SITE_URL = (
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
        return httpx.Response(200, text=HOMEPAGE_FIND_SITE_URL)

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


# --- LinkResolver.load() refuses downgrades. ---

PAGE_URL = "https://example.test/catalogue/alpha/saison1/vostfr/"
PAGE_HTML = (
    '<script data-source="bdd">var eps1 = ["lien:101"];'
    'var epsJeton = "fixture-token"; var epsOrdreFinal = true;</script>'
)


def assert_no_cleartext_load(requested):
    assert [url for url in requested if url.startswith("http://")] == []


@pytest.mark.asyncio
async def test_load_downgrade_refused_before_cleartext_request():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.scheme == "https":
            return httpx.Response(
                302,
                headers={
                    "Location": "http://example.test/catalogue/alpha/saison1/vostfr/"
                },
            )
        return httpx.Response(200, text=PAGE_HTML)

    client, requested = recording_client(handler)
    async with client:
        resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="downgrade"):
            await resolver.load()

    # Refused before the cleartext hop: page_url not adopted, no page
    # data (so no lien.php token can be sent over http either).
    assert resolver.page_url == PAGE_URL
    assert resolver.data is None
    assert requested == [PAGE_URL]
    assert_no_cleartext_load(requested)


@pytest.mark.asyncio
async def test_load_laundered_downgrade_refused_before_cleartext():
    # https example -> https other -> http example: no single hop
    # downgrades its own host, but example was already reached over
    # https in this chain, so the http hop is refused up front.
    _delays, fake_sleep = make_sleep_recorder()
    locations = {
        "example.test": "https://other.example.test/catalogue/alpha/saison1/vostfr/",
        "other.example.test": "http://example.test/catalogue/alpha/saison1/vostfr/",
    }

    def handler(request):
        location = locations.get(request.url.host)
        if request.url.scheme == "https" and location is not None:
            return httpx.Response(302, headers={"Location": location})
        return httpx.Response(200, text=PAGE_HTML)

    client, requested = recording_client(handler)
    async with client:
        resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="downgrade"):
            await resolver.load()

    assert resolver.page_url == PAGE_URL
    assert resolver.data is None
    assert requested == [
        PAGE_URL,
        "https://other.example.test/catalogue/alpha/saison1/vostfr/",
    ]
    assert_no_cleartext_load(requested)


@pytest.mark.asyncio
async def test_load_cross_host_http_redirect_is_followed_and_adopted():
    # A cross-host http target is a new origin, not a downgrade of a
    # known https host: followed and its final URL adopted, like the
    # catalogue/season fetches.
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.host == "example.test":
            return httpx.Response(
                302,
                headers={
                    "Location": "http://new.example.test/catalogue/alpha/saison1/vostfr/"
                },
            )
        return httpx.Response(200, text=PAGE_HTML)

    client, requested = recording_client(handler)
    async with client:
        resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
        text = await resolver.load()

    assert text == PAGE_HTML
    assert resolver.page_url == (
        "http://new.example.test/catalogue/alpha/saison1/vostfr/"
    )
    assert resolver.data is not None
    assert resolver.data.token == "fixture-token"
    assert requested == [
        PAGE_URL,
        "http://new.example.test/catalogue/alpha/saison1/vostfr/",
    ]


# --- Coherent redirect semantics. ---

BDD_HTML_REDIRECT_SEMANTICS = (
    '<script data-source="bdd">var eps1 = ["lien:101"];'
    'var epsJeton = "fixture-token"; var epsOrdreFinal = true;</script>'
    "<script>resetListe();\n\tfinirListe(1);</script>"
)
CATALOGUE_HTML_REDIRECT_SEMANTICS = (
    '<script>panneauAnime("Saison 1", "saison1/vostfr");</script>'
)
SEARCH_PAGE = (
    '<html><body><div class="as-carte" data-url="/catalogue/alpha/" '
    'data-nom="Alpha" data-img="/alpha.jpg"><h3>Alpha</h3></div></body></html>'
)
HOMEPAGE_REDIRECT_SEMANTICS = (
    "<html><body><!-- ajouts animes -->"
    '<div class="as-carte" data-url="/catalogue/alpha/" data-nom="Alpha" '
    'data-img="/alpha.jpg">'
    '<a class="as-carte-lien" href="/catalogue/alpha/saison1/vostfr/">'
    '<span class="as-badge as-badge-anime">Anime</span>'
    '<img title="VOSTFR">'
    "<h3>Alpha</h3>"
    '<div class="as-carte-info"><span>S1 Épisode 3</span>'
    '<span class="as-carte-temps">Aujourd&#039;hui \u00b7 17:20</span></div>'
    "</a></div></body></html>"
)


# A route is (match, status, payload): match is space-separated
# key:value httpx.URL attributes (scheme/host/path/path_suffix);
# payload is the Location for a 302, a dict for JSON, else text.
# First match wins; no match is a 404. Returns (handler, requests).
def _handler_redirect_semantics(routes):
    requests = []

    def handler(request):
        requests.append(request)
        for match, status, payload in routes:
            tokens = (token.split(":", 1) for token in match.split())
            if all(
                request.url.path.endswith(value)
                if key == "path_suffix"
                else getattr(request.url, key) == value
                for key, value in tokens
            ):
                if status == 302:
                    return httpx.Response(302, headers={"Location": payload})
                if isinstance(payload, dict):
                    return httpx.Response(status, json=payload)
                return httpx.Response(status, text=payload)
        return httpx.Response(404)

    return handler, requests


# (kind, routes, start_url, expected_base); expected_base is only
# used by the search cases, where cards resolve against it.
CASES_REDIRECT_SEMANTICS = [
    pytest.param(
        "api-302",
        [
            (
                "path:/api/lien.php",
                302,
                "https://new.example.test/api/lien.php?j=secret-token",
            ),
            ("", 200, BDD_HTML_REDIRECT_SEMANTICS),
        ],
        "https://example.test/catalogue/alpha/saison1/vostfr/",
        None,
        id="api-302-redirect-error-redacted-location-retried",
    ),
    pytest.param(
        "catalogue-adopt",
        [
            ("host:old.example.test", 302, "https://new.example.test/catalogue/alpha/"),
            ("", 200, CATALOGUE_HTML_REDIRECT_SEMANTICS),
        ],
        "https://old.example.test/catalogue/alpha/",
        None,
        id="catalogue-redirect-cross-origin-adopts-final-url",
    ),
    pytest.param(
        "catalogue-downgrade",
        [
            ("scheme:https", 302, "http://example.test/catalogue/alpha/"),
            ("", 200, CATALOGUE_HTML_REDIRECT_SEMANTICS),
        ],
        "https://example.test/catalogue/alpha/",
        None,
        id="catalogue-downgrade-same-host-refused-not-cached",
    ),
    pytest.param(
        "season-adopt",
        [
            ("path:/api/lien.php", 200, {"u": "https://video.test/101"}),
            (
                "host:old.example.test path_suffix:/vostfr/",
                302,
                "https://new.example.test/catalogue/alpha/saison1/vostfr/",
            ),
            (
                "host:new.example.test path_suffix:/vostfr/",
                200,
                BDD_HTML_REDIRECT_SEMANTICS,
            ),
        ],
        "https://old.example.test/catalogue/alpha/saison1/",
        None,
        id="season-redirect-cross-origin-adopts-final-url",
    ),
    pytest.param(
        "season-downgrade",
        [
            (
                "scheme:https path_suffix:/vostfr/",
                302,
                "http://example.test/catalogue/alpha/saison1/vostfr/",
            ),
            ("scheme:http path_suffix:/vostfr/", 200, BDD_HTML_REDIRECT_SEMANTICS),
        ],
        "https://example.test/catalogue/alpha/saison1/",
        None,
        id="season-downgrade-same-host-refused",
    ),
    pytest.param(
        "search",
        [
            (
                "host:old.example.test",
                302,
                "https://new.example.test/catalogue/?search=alpha",
            ),
            ("", 200, SEARCH_PAGE),
        ],
        "https://old.example.test/",
        "https://new.example.test",
        id="search-redirect-cross-origin-resolves-cards-against-final-url",
    ),
    pytest.param(
        "search-downgrade",
        [
            ("scheme:https", 302, "http://example.test/catalogue/?search=alpha"),
            ("", 200, SEARCH_PAGE),
        ],
        "https://example.test/",
        None,
        id="search-downgrade-same-host-refused-before-cleartext",
    ),
    pytest.param(
        "new-episodes",
        [
            ("host:old.example.test", 302, "https://new.example.test/"),
            ("", 200, HOMEPAGE_REDIRECT_SEMANTICS),
        ],
        "https://old.example.test/",
        None,
        id="new-episodes-redirect-cross-origin-resolves-cards-against-final",
    ),
]


@pytest.mark.parametrize(
    ("kind", "routes", "start_url", "expected_base"), CASES_REDIRECT_SEMANTICS
)
@pytest.mark.asyncio
async def test_redirect_semantics(kind, routes, start_url, expected_base):
    delays, fake_sleep = make_sleep_recorder()
    handler, requests = _handler_redirect_semantics(routes)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        if kind == "api-302":
            resolver = LinkResolver(client, start_url, sleep=fake_sleep)
            with pytest.raises(SiteRequestError) as excinfo:
                await resolver.resolve("lien:101")
            message = str(excinfo.value)
            assert excinfo.value.status_code == 302
            assert "https://new.example.test/api/lien.php" in message
            assert "secret-token" not in message
            assert "did not return JSON" not in message
            # A residual 3xx is not definitive: the resolver retries it.
            assert len([r for r in requests if r.url.path == "/api/lien.php"]) == 3
            assert delays == [1, 3]
        elif kind == "catalogue-adopt":
            catalogue = Catalogue(start_url, client=client, sleep=fake_sleep)
            seasons = await catalogue.seasons()
            assert catalogue.url == "https://new.example.test/catalogue/alpha/"
            assert catalogue.site_url == "https://new.example.test/"
            assert [s.url for s in seasons] == [
                "https://new.example.test/catalogue/alpha/saison1/"
            ]
        elif kind == "catalogue-downgrade":
            catalogue = Catalogue(start_url, client=client, sleep=fake_sleep)
            with pytest.raises(SiteRequestError, match="downgrade"):
                await catalogue.page()
            # Not definitive: the next call re-issues a GET.
            with pytest.raises(SiteRequestError, match="downgrade"):
                await catalogue.page()
            assert catalogue.url == start_url
            # Refused before the cleartext request,
            # so each call issues only its https GET.
            assert [str(r.url) for r in requests] == [start_url] * 2
        elif kind == "season-adopt":
            season = Season(start_url, client=client, sleep=fake_sleep)
            episodes = await season.episodes()
            resolver = episodes[0].languages["vostfr"].resolver
            assert resolver is not None
            assert await resolver.resolve("lien:101") == "https://video.test/101"
            assert season.url == "https://new.example.test/catalogue/alpha/saison1/"
            assert season.site_url == "https://new.example.test/"
            assert resolver.page_url == (
                "https://new.example.test/catalogue/alpha/saison1/vostfr/"
            )
            api_hosts = [r.url.host for r in requests if r.url.path == "/api/lien.php"]
            assert api_hosts == ["new.example.test"]
        elif kind == "season-downgrade":
            season = Season(start_url, client=client, sleep=fake_sleep)
            with pytest.raises(SiteRequestError, match="downgrade"):
                await season.episodes()
            assert season.url == start_url
        elif kind == "search-downgrade":
            # Refused before the cleartext request;
            # no page served with an https card base.
            anime_sama = AnimeSama(start_url, client=client, sleep=fake_sleep)
            with pytest.raises(SiteRequestError, match="downgrade"):
                await anime_sama.search("alpha")
            assert [str(r.url) for r in requests] == [
                "https://example.test/catalogue/?search=alpha"
            ]
        elif kind == "search":
            anime_sama = AnimeSama(start_url, client=client, sleep=fake_sleep)
            results = await anime_sama.search("alpha")
            assert [c.url for c in results] == [f"{expected_base}/catalogue/alpha/"]
            assert [c.image_url for c in results] == [f"{expected_base}/alpha.jpg"]
        else:  # new-episodes
            anime_sama = AnimeSama(start_url, client=client, sleep=fake_sleep)
            episodes = await anime_sama.new_episodes(now=datetime(2026, 12, 19, 18, 31))
            assert [e.page_url for e in episodes] == [
                "https://new.example.test/catalogue/alpha/saison1/vostfr/"
            ]
            assert [e.image_url for e in episodes] == [
                "https://new.example.test/alpha.jpg"
            ]


# --- LinkResolver page-URL adoption hygiene. ---

PAGE_URL_ADOPTION = "https://example.test/saison1/vostfr/"
HTML = (
    '<script data-source="bdd">var eps1 = ["lien:11", "lien:12"];'
    ' var epsJeton = "fresh-token"; var epsOrdreFinal = true;</script>'
)
SECRETS = ("page-secret", "query-secret", "fragment-secret")


async def _no_sleep(_delay: float) -> None:
    return None


@pytest.mark.asyncio
async def test_load_adopts_redirect_url_without_userinfo_query_fragment():
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/saison1/vostfr/":
            return httpx.Response(
                302,
                headers={
                    "Location": (
                        "https://user:page-secret@mirror.test:8443"
                        "/saison1/final/?token=query-secret#fragment-secret"
                    )
                },
            )
        if request.url.path == "/saison1/final/":
            return httpx.Response(200, text=HTML)
        return httpx.Response(200, json={"u": "https://video.test/2"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = LinkResolver(client, PAGE_URL_ADOPTION, sleep=_no_sleep)
        await resolver.load()
        assert await resolver.resolve("lien:12") == "https://video.test/2"

    assert resolver.page_url == "https://mirror.test:8443/saison1/final/"
    api_request = requests[-1]
    assert str(api_request.url).startswith("https://mirror.test:8443/api/lien.php?")
    assert api_request.url.username == ""
    assert api_request.url.password == ""
    assert api_request.headers["referer"] == "https://mirror.test:8443/saison1/final/"
    for secret in SECRETS:
        assert secret not in resolver.page_url
        assert secret not in str(api_request.url)
        assert secret not in api_request.headers["referer"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dirty_page_url", "clean_page_url"),
    [
        (
            (
                "https://user:page-secret@example.test:8443/saison1/vostfr/"
                "?token=query-secret#fragment-secret"
            ),
            "https://example.test:8443/saison1/vostfr/",
        ),
        (
            (
                "https://user:page-secret@[2001:db8::1]:8443/saison1/vostfr/"
                "?token=query-secret#fragment-secret"
            ),
            "https://[2001:db8::1]:8443/saison1/vostfr/",
        ),
    ],
)
async def test_api_referer_and_base_sanitized_for_dirty_page_url(
    dirty_page_url, clean_page_url
):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"u": "https://video.test/2"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = LinkResolver(client, dirty_page_url, sleep=_no_sleep)
        resolver.data = parse_page(HTML)
        assert await resolver.resolve("lien:12") == "https://video.test/2"

    assert len(requests) == 1
    api_request = requests[0]
    origin = clean_page_url.split("/saison1/")[0]
    assert str(api_request.url).startswith(f"{origin}/api/lien.php?")
    assert api_request.url.username == ""
    assert api_request.url.password == ""
    assert api_request.headers["referer"] == clean_page_url
    for secret in SECRETS:
        assert secret not in str(api_request.url)
        assert secret not in api_request.headers["referer"]


@pytest.mark.asyncio
async def test_invalid_adopted_url_leaves_page_url_data_and_cache_unchanged(
    monkeypatch,
):
    class FakeResponse:
        status_code = 200
        text = HTML
        url = (
            "ftp://user:page-secret@example.test/saison1/final/"
            "?token=query-secret#fragment-secret"
        )

    async def fake_get(client: object, url: str, *, sleep: object) -> httpx.Response:
        return cast(httpx.Response, FakeResponse())

    monkeypatch.setattr(link_resolver_module, "get_without_downgrade", fake_get)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200))
    ) as client:
        resolver = LinkResolver(client, PAGE_URL_ADOPTION, sleep=_no_sleep)
        resolver.data = parse_page(HTML)
        old_data = resolver.data
        resolver.cache = {("fresh-token", "12"): "https://video.test/2"}
        with pytest.raises(LinkError) as excinfo:
            await resolver.load()

    for secret in SECRETS:
        assert secret not in str(excinfo.value)
    assert resolver.page_url == PAGE_URL_ADOPTION
    assert resolver.data is old_data
    assert resolver.cache == {("fresh-token", "12"): "https://video.test/2"}


@pytest.mark.asyncio
async def test_api_refuses_invalid_page_url_without_any_request():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"u": "https://video.test/2"})

    dirty_page_url = (
        "ftp://user:page-secret@example.test/saison1/vostfr/"
        "?token=query-secret#fragment-secret"
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = LinkResolver(client, dirty_page_url, sleep=_no_sleep)
        resolver.data = parse_page(HTML)
        with pytest.raises(LinkError) as excinfo:
            await resolver.resolve("lien:12")

    assert requests == []
    for secret in SECRETS:
        assert secret not in str(excinfo.value)


# --- Final 5xx status_code + redirect docstring. ---

URL = "https://example.test/page?token=query-secret"


@pytest.mark.asyncio
async def test_final_5xx_after_retries_keeps_last_status_code():
    delays, fake_sleep = make_sleep_recorder()
    statuses = iter([500, 502, 503])
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(next(statuses), text="server error")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError) as excinfo:
            await get_with_retries(client, URL, sleep=fake_sleep)

    assert excinfo.value.status_code == 503
    assert "503" in str(excinfo.value)
    assert "query-secret" not in str(excinfo.value)
    assert len(requests) == 3
    assert delays == [0.5, 1.0]


@pytest.mark.asyncio
async def test_single_attempt_5xx_keeps_status_code():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        return httpx.Response(503, text="server error")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError) as excinfo:
            await get_with_retries(client, URL, attempts=1, sleep=fake_sleep)

    assert excinfo.value.status_code == 503


@pytest.mark.asyncio
async def test_transport_failure_without_response_keeps_none_status_code():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        raise httpx.ConnectError("connection refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError) as excinfo:
            await get_with_retries(client, URL, sleep=fake_sleep)

    assert excinfo.value.status_code is None
    assert len(requests) == 3


@pytest.mark.asyncio
async def test_5xx_then_transport_final_keeps_none_status_code():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(503, text="server error")
        raise httpx.ConnectError("connection refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError) as excinfo:
            await get_with_retries(client, URL, attempts=2, sleep=fake_sleep)

    # The final failure has no response: None stays legitimate there.
    assert excinfo.value.status_code is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [408, 429])
async def test_exhausted_retryable_4xx_is_returned_with_its_status(status):
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        return httpx.Response(status, headers={"Retry-After": "0"}, text="retry")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await get_with_retries(client, URL, sleep=fake_sleep)

    # No sibling defect: an exhausted 408/429 is returned to the
    # caller, and error_for_response already carries its status.
    assert response.status_code == status
    assert error_for_response(response).status_code == status


@pytest.mark.parametrize(
    "status,expected",
    [
        (299, False),
        (300, True),
        (301, True),
        (302, True),
        (303, True),
        (304, True),
        (305, True),
        (307, True),
        (308, True),
        (399, True),
        (400, False),
    ],
)
@pytest.mark.parametrize("with_location", [False, True])
def test_is_redirect_status_is_exactly_300_to_399(status, expected, with_location):
    headers = {"Location": "https://new.example.test/"} if with_location else {}
    response = httpx.Response(status, headers=headers)

    assert is_redirect_status(response) is expected
    # Same range as httpx's own is_redirect, Location or not.
    assert is_redirect_status(response) is response.is_redirect


def test_is_redirect_status_docstring_names_the_real_contract():
    doc = is_redirect_status.__doc__ or ""

    assert "300" in doc and "399" in doc
    assert "has_redirect_location" in doc
    assert "Wider than ``httpx.Response.is_redirect``" not in doc


# --- Truncated/trailing/multi-member bodies. ---


class PiecesStream(httpx.AsyncByteStream):
    def __init__(self, pieces: list[bytes]) -> None:
        self._pieces = pieces

    async def __aiter__(self):
        for piece in self._pieces:
            yield piece


async def fetch(pieces: bytes | list[bytes], encoding: str) -> httpx.Response:
    if isinstance(pieces, bytes):
        pieces = [pieces]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=PiecesStream(pieces),
            headers={"Content-Encoding": encoding},
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        return await get_with_retries(client, "https://example.test/page")


def raw_deflate(body: bytes) -> bytes:
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return compressor.compress(body) + compressor.flush()


@pytest.mark.parametrize(
    ("content", "encoding"),
    [
        (gzip.compress(b"plain body")[:-8], "gzip"),
        (gzip.compress(b"plain body" * 100)[:20], "gzip"),
        (zlib.compress(b"plain body")[:-4], "deflate"),
        (raw_deflate(b"plain body")[:-2], "deflate"),
        (b"", "gzip"),
        (b"", "deflate"),
    ],
)
async def test_truncated_body_is_refused(content, encoding):
    with pytest.raises(SiteRequestError, match="truncated"):
        await fetch(content, encoding)


async def test_truncated_second_gzip_member_is_refused():
    content = gzip.compress(b"first ") + gzip.compress(b"second")[:5]
    with pytest.raises(SiteRequestError, match="truncated"):
        await fetch(content, "gzip")


async def test_multi_member_gzip_is_decoded_whole():
    content = gzip.compress(b"first ") + gzip.compress(b"second")
    response = await fetch(content, "gzip")
    assert response.content == b"first second"


async def test_multi_member_gzip_split_across_chunks():
    first = gzip.compress(b"first ")
    second = gzip.compress(b"second")
    pieces = [first, second[:5], second[5:]]
    response = await fetch(pieces, "gzip")
    assert response.content == b"first second"


async def test_multi_member_gzip_at_exact_chunk_boundary():
    # First member expands to exactly two read chunks: the decoder
    # reaches eof with a full output piece and the next member in
    # unused_data, which must be chained, not re-fed to the ended
    # decompressor.
    content = gzip.compress(b"A" * (2 * 65536)) + gzip.compress(b"B")
    response = await fetch(content, "gzip")
    assert response.content == b"A" * (2 * 65536) + b"B"


@pytest.mark.parametrize(
    ("pieces", "encoding"),
    [
        (gzip.compress(b"plain body") + b"GARBAGE!", "gzip"),
        ([gzip.compress(b"plain body"), b"GARBAGE!"], "gzip"),
        (zlib.compress(b"plain body") + b"GARBAGE!", "deflate"),
        ([zlib.compress(b"plain body"), b"GARBAGE!"], "deflate"),
        (raw_deflate(b"plain body") + b"GARBAGE!", "deflate"),
    ],
)
async def test_trailing_bytes_after_stream_end_are_refused(pieces, encoding):
    with pytest.raises(SiteRequestError):
        await fetch(pieces, encoding)


async def test_2000_encoding_layers_are_refused_not_recursed():
    encoding = ", ".join(["gzip"] * 2000)
    with pytest.raises(SiteRequestError, match="layers"):
        await fetch(gzip.compress(b"plain body"), encoding)


async def test_five_encoding_layers_still_decode():
    content = b"plain body"
    for _ in range(5):
        content = gzip.compress(content)
    response = await fetch(content, ", ".join(["gzip"] * 5))
    assert response.content == b"plain body"


async def test_multi_member_gzip_still_counts_toward_the_cap():
    member = gzip.compress(b"\0" * (6 * 1024 * 1024))
    with pytest.raises(SiteRequestError, match="larger than"):
        await fetch(member + member, "gzip")


# --- The body cap bounds decompression memory. ---

CAP_BYTES = 10 * 1024 * 1024
# Cap plus a wide margin for the current chunk and httpx/asyncio
# overhead: still far below the 50 MiB decompressed body, so a peak
# under this bound proves the decompression itself is bounded.
PEAK_BOUND_BYTES = 20 * 1024 * 1024


class OneChunkStream(httpx.AsyncByteStream):
    def __init__(self, content: bytes) -> None:
        self._content = content

    async def __aiter__(self):
        yield self._content


async def fetch_capped_body(
    content: bytes, encoding: str | None, *, streamed: bool = False
) -> httpx.Response:
    headers = {} if encoding is None else {"Content-Encoding": encoding}

    def handler(request: httpx.Request) -> httpx.Response:
        if streamed:
            return httpx.Response(200, stream=OneChunkStream(content), headers=headers)
        return httpx.Response(200, content=content, headers=headers)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        return await get_with_retries(client, "https://example.test/page")


async def test_gzip_bomb_peak_memory_is_bounded_by_the_cap():
    bomb = gzip.compress(b"\0" * (50 * 1024 * 1024))
    # Warm up lazy allocations, then measure only the bomb fetch.
    await fetch_capped_body(gzip.compress(b"warm up"), "gzip", streamed=True)
    gc.collect()
    if tracemalloc.is_tracing():
        tracemalloc.stop()
    tracemalloc.start()
    try:
        with pytest.raises(SiteRequestError, match="larger than"):
            await fetch_capped_body(bomb, "gzip", streamed=True)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < PEAK_BOUND_BYTES, (
        f"peak {peak / 1024 / 1024:.1f} MiB for a 50 MiB gzip body "
        f"refused at the {CAP_BYTES // 1024 // 1024} MiB cap"
    )


@pytest.mark.parametrize(
    ("content", "encoding"),
    [
        (b"plain body", None),
        (b"plain body", "identity"),
        (gzip.compress(b"plain body"), "gzip"),
        (zlib.compress(b"plain body"), "deflate"),
        (gzip.compress(gzip.compress(b"plain body")), "gzip, gzip"),
    ],
)
@pytest.mark.parametrize("streamed", [False, True])
async def test_normal_body_is_unchanged(content, encoding, streamed):
    response = await fetch_capped_body(content, encoding, streamed=streamed)
    assert response.content == b"plain body"
    assert "content-encoding" not in response.headers


async def test_raw_deflate_body_is_unchanged():
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    content = compressor.compress(b"plain body") + compressor.flush()
    response = await fetch_capped_body(content, "deflate", streamed=True)
    assert response.content == b"plain body"


async def test_oversized_identity_body_is_still_refused():
    with pytest.raises(SiteRequestError, match="larger than"):
        await fetch_capped_body(b"x" * (CAP_BYTES + 1), None, streamed=True)


async def test_corrupt_gzip_still_raises_site_request_error():
    with pytest.raises(SiteRequestError):
        await fetch_capped_body(b"not gzip at all", "gzip", streamed=True)


# --- Bounds on response body, lien ID, API error. ---

HTML_RESPONSE_BOUNDS = (
    '<script data-source="bdd">var eps1=["lien:11"]; '
    'var epsJeton="token"; var epsOrdreFinal=true;</script>'
)


class RecordingStream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.pulled = 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.pulled += 1
            yield chunk


def make_resolver(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def no_sleep(delay):
        return None

    resolver = LinkResolver(
        client, "https://example.test/saison1/vostfr/", sleep=no_sleep
    )
    resolver.data = parse_page(HTML_RESPONSE_BOUNDS)
    return resolver


@pytest.mark.asyncio
async def test_oversized_body_is_refused_without_retry(monkeypatch):
    monkeypatch.setattr(site_http, "_MAX_RESPONSE_BODY_BYTES", 8, raising=False)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=b"123456789")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError, match="larger than 8 bytes"):
            await get_with_retries(client, "https://example.test/page")

    assert len(requests) == 1


@pytest.mark.asyncio
async def test_body_at_cap_is_accepted(monkeypatch):
    monkeypatch.setattr(site_http, "_MAX_RESPONSE_BODY_BYTES", 8, raising=False)
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=b"12345678")
    )
    async with httpx.AsyncClient(transport=transport) as client:
        response = await get_with_retries(client, "https://example.test/page")

    assert response.text == "12345678"


@pytest.mark.asyncio
async def test_oversized_stream_stops_before_consuming_everything(monkeypatch):
    monkeypatch.setattr(site_http, "_MAX_RESPONSE_BODY_BYTES", 8, raising=False)
    stream = RecordingStream([b"x" * 70_000, b"y" * 70_000, b"z" * 70_000])
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=stream))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(SiteRequestError, match="larger than 8 bytes"):
            await get_with_retries(client, "https://example.test/page")

    assert stream.pulled == 1


@pytest.mark.asyncio
async def test_oversized_retryable_body_is_not_read(monkeypatch):
    monkeypatch.setattr(site_http, "_MAX_RESPONSE_BODY_BYTES", 8, raising=False)
    stream = RecordingStream([b"x" * 70_000])
    delays, fake_sleep = make_sleep_recorder()
    responses = iter(
        [httpx.Response(500, stream=stream), httpx.Response(200, text="ok")]
    )
    transport = httpx.MockTransport(lambda request: next(responses))
    async with httpx.AsyncClient(transport=transport) as client:
        response = await get_with_retries(
            client, "https://example.test/page", sleep=fake_sleep
        )

    assert response.text == "ok"
    assert stream.pulled == 0
    assert delays == [0.5]


@pytest.mark.asyncio
@pytest.mark.parametrize("reference", ["lien:" + "1" * 21, "lien:١٢٣"])
async def test_lien_identifier_is_bounded_ascii_digits(reference):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"u": "https://video.test/1"})

    resolver = make_resolver(handler)
    with pytest.raises(LinkError, match="Invalid lien ID"):
        await resolver.resolve(reference)
    await resolver.client.aclose()

    assert calls == []


@pytest.mark.asyncio
async def test_lien_identifier_at_cap_is_accepted():
    resolver = make_resolver(
        lambda request: httpx.Response(200, json={"u": "https://video.test/1"})
    )
    assert await resolver.resolve("lien:" + "1" * 20) == "https://video.test/1"
    await resolver.client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["x" * 5000, {"detail": "y" * 5000}])
async def test_api_error_field_is_truncated(error):
    resolver = make_resolver(
        lambda request: httpx.Response(200, json={"erreur": error})
    )
    with pytest.raises(LinkError) as caught:
        await resolver.resolve("lien:11")
    await resolver.client.aclose()

    message = str(caught.value)
    assert message.startswith("API error: ")
    assert "truncated" in message
    assert len(message) <= 260


@pytest.mark.asyncio
async def test_retry_after_header_is_truncated():
    resolver = make_resolver(
        lambda request: httpx.Response(429, headers={"Retry-After": "9" * 5000})
    )
    with pytest.raises(RateLimitedError) as caught:
        await resolver.resolve("lien:11")
    await resolver.client.aclose()

    message = str(caught.value)
    assert "truncated" in message
    assert len(message) <= 300
