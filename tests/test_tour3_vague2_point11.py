"""Tour 3 vague 2 point 11: coherent redirect semantics.

A 302 from the link API is a redirect error (redacted Location,
retried by the resolver loop), not a JSON parse failure. Catalogue
and season pages adopt the final response URL for later relative
resolution, except an https->http downgrade to the same host, which
is refused like in find_site_url (tour 3 vague 1 point 4) -- before
any cleartext request since revue 3 point 2, search and homepage
included. Search and new-episode cards resolve against the final
response URL when it is usable, falling back to the site URL
otherwise.
"""

from datetime import datetime

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.link_resolver import LinkResolver
from anime_sama_api.season import Season
from anime_sama_api.site_http import SiteRequestError
from anime_sama_api.top_level import AnimeSama
from tests.helpers import make_sleep_recorder

pytest_plugins = ("pytest_asyncio",)

BDD_HTML = (
    '<script data-source="bdd">var eps1 = ["lien:101"];'
    'var epsJeton = "fixture-token"; var epsOrdreFinal = true;</script>'
    "<script>resetListe();\n\tfinirListe(1);</script>"
)
CATALOGUE_HTML = '<script>panneauAnime("Saison 1", "saison1/vostfr");</script>'
SEARCH_PAGE = (
    '<html><body><div class="as-carte" data-url="/catalogue/alpha/" '
    'data-nom="Alpha" data-img="/alpha.jpg"><h3>Alpha</h3></div></body></html>'
)
HOMEPAGE = (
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
def _handler(routes):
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
CASES = [
    pytest.param(
        "api-302",
        [
            (
                "path:/api/lien.php",
                302,
                "https://new.example.test/api/lien.php?j=secret-token",
            ),
            ("", 200, BDD_HTML),
        ],
        "https://example.test/catalogue/alpha/saison1/vostfr/",
        None,
        id="api-302-redirect-error-redacted-location-retried",
    ),
    pytest.param(
        "catalogue-adopt",
        [
            ("host:old.example.test", 302, "https://new.example.test/catalogue/alpha/"),
            ("", 200, CATALOGUE_HTML),
        ],
        "https://old.example.test/catalogue/alpha/",
        None,
        id="catalogue-redirect-cross-origin-adopts-final-url",
    ),
    pytest.param(
        "catalogue-downgrade",
        [
            ("scheme:https", 302, "http://example.test/catalogue/alpha/"),
            ("", 200, CATALOGUE_HTML),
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
            ("host:new.example.test path_suffix:/vostfr/", 200, BDD_HTML),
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
            ("scheme:http path_suffix:/vostfr/", 200, BDD_HTML),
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
            ("", 200, HOMEPAGE),
        ],
        "https://old.example.test/",
        None,
        id="new-episodes-redirect-cross-origin-resolves-cards-against-final",
    ),
]


@pytest.mark.parametrize(("kind", "routes", "start_url", "expected_base"), CASES)
@pytest.mark.asyncio
async def test_redirect_semantics(kind, routes, start_url, expected_base):
    delays, fake_sleep = make_sleep_recorder()
    handler, requests = _handler(routes)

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
            # Revue 3 point 2: refused before the cleartext request,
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
            # Revue 3 point 2: refused before the cleartext request;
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
