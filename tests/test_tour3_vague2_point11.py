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
    '<div class="as-carte-info"><span>S1 Épisode 3</span>'
    '<span class="as-carte-temps">Aujourd&#039;hui \u00b7 17:20</span></div>'
    "</a></div></body></html>"
)


@pytest.mark.asyncio
async def test_api_302_is_redirect_error_with_redacted_location_and_retried():
    delays, fake_sleep = make_sleep_recorder()
    api_hits = []

    def handler(request):
        if request.url.path == "/api/lien.php":
            api_hits.append(request)
            return httpx.Response(
                302,
                headers={
                    "Location": "https://new.example.test/api/lien.php?j=secret-token"
                },
                text="redirect-body",
            )
        return httpx.Response(200, text=BDD_HTML)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = LinkResolver(
            client,
            "https://example.test/catalogue/alpha/saison1/vostfr/",
            sleep=fake_sleep,
        )
        with pytest.raises(SiteRequestError) as excinfo:
            await resolver.resolve("lien:101")

    message = str(excinfo.value)
    assert excinfo.value.status_code == 302
    assert "https://new.example.test/api/lien.php" in message
    assert "secret-token" not in message
    assert "did not return JSON" not in message
    # A residual 3xx is not definitive: the resolver loop retries it.
    assert len(api_hits) == 3
    assert delays == [1, 3]


@pytest.mark.asyncio
async def test_catalogue_redirect_cross_origin_adopts_final_url():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.host == "old.example.test":
            return httpx.Response(
                302,
                headers={"Location": "https://new.example.test/catalogue/alpha/"},
            )
        return httpx.Response(200, text=CATALOGUE_HTML)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(
            "https://old.example.test/catalogue/alpha/",
            client=client,
            sleep=fake_sleep,
        )
        seasons = await catalogue.seasons()

    assert catalogue.url == "https://new.example.test/catalogue/alpha/"
    assert catalogue.site_url == "https://new.example.test/"
    assert [season.url for season in seasons] == [
        "https://new.example.test/catalogue/alpha/saison1/"
    ]


@pytest.mark.asyncio
async def test_catalogue_downgrade_same_host_is_refused_and_not_cached():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.scheme == "https":
            return httpx.Response(
                302, headers={"Location": "http://example.test/catalogue/alpha/"}
            )
        return httpx.Response(200, text=CATALOGUE_HTML)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/",
            client=client,
            sleep=fake_sleep,
        )
        with pytest.raises(SiteRequestError, match="downgrade"):
            await catalogue.page()
        # Not a definitive failure: the next call re-issues a GET.
        with pytest.raises(SiteRequestError, match="downgrade"):
            await catalogue.page()

    assert catalogue.url == "https://example.test/catalogue/alpha/"
    # Revue 3 point 2: the downgrade is refused before the cleartext
    # request, so each call issues only its https GET.
    assert [str(request.url) for request in requests] == [
        "https://example.test/catalogue/alpha/"
    ] * 2


@pytest.mark.asyncio
async def test_season_redirect_cross_origin_adopts_final_url():
    _delays, fake_sleep = make_sleep_recorder()
    api_hosts = []

    def handler(request):
        if request.url.path == "/api/lien.php":
            api_hosts.append(request.url.host)
            return httpx.Response(200, json={"u": "https://video.test/101"})
        if request.url.host == "old.example.test" and request.url.path.endswith(
            "/vostfr/"
        ):
            return httpx.Response(
                302,
                headers={
                    "Location": "https://new.example.test"
                    "/catalogue/alpha/saison1/vostfr/"
                },
            )
        if request.url.host == "new.example.test" and request.url.path.endswith(
            "/vostfr/"
        ):
            return httpx.Response(200, text=BDD_HTML)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(
            "https://old.example.test/catalogue/alpha/saison1/",
            client=client,
            sleep=fake_sleep,
        )
        episodes = await season.episodes()
        resolver = episodes[0].languages["vostfr"].resolver
        assert resolver is not None
        assert await resolver.resolve("lien:101") == "https://video.test/101"

    assert season.url == "https://new.example.test/catalogue/alpha/saison1/"
    assert season.site_url == "https://new.example.test/"
    assert resolver.page_url == (
        "https://new.example.test/catalogue/alpha/saison1/vostfr/"
    )
    assert api_hosts == ["new.example.test"]


@pytest.mark.asyncio
async def test_season_downgrade_same_host_is_refused():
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

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(
            "https://example.test/catalogue/alpha/saison1/",
            client=client,
            sleep=fake_sleep,
        )
        with pytest.raises(SiteRequestError, match="downgrade"):
            await season.episodes()

    assert season.url == "https://example.test/catalogue/alpha/saison1/"


@pytest.mark.asyncio
async def test_search_redirect_cross_origin_resolves_cards_against_final_url():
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

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(
            "https://old.example.test/", client=client, sleep=fake_sleep
        )
        results = await anime_sama.search("alpha")

    assert [catalogue.url for catalogue in results] == [
        "https://new.example.test/catalogue/alpha/"
    ]
    assert [catalogue.image_url for catalogue in results] == [
        "https://new.example.test/alpha.jpg"
    ]


@pytest.mark.asyncio
async def test_search_downgrade_same_host_is_refused_before_cleartext():
    # Revue 3 point 2: search no longer serves the downgraded page
    # with an https card base; it refuses before the http request.
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.scheme == "https":
            return httpx.Response(
                302,
                headers={"Location": "http://example.test/catalogue/?search=alpha"},
            )
        return httpx.Response(200, text=f"<html><body>{SEARCH_CARD}</body></html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama("https://example.test/", client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="downgrade"):
            await anime_sama.search("alpha")

    assert [str(request.url) for request in requests] == [
        "https://example.test/catalogue/?search=alpha"
    ]


@pytest.mark.asyncio
async def test_new_episodes_redirect_cross_origin_resolves_cards_against_final():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.host == "old.example.test":
            return httpx.Response(
                302, headers={"Location": "https://new.example.test/"}
            )
        return httpx.Response(200, text=HOMEPAGE)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(
            "https://old.example.test/", client=client, sleep=fake_sleep
        )
        episodes = await anime_sama.new_episodes(now=datetime(2026, 12, 19, 18, 31))

    assert [episode.page_url for episode in episodes] == [
        "https://new.example.test/catalogue/alpha/saison1/vostfr/"
    ]
    assert [episode.image_url for episode in episodes] == [
        "https://new.example.test/alpha.jpg"
    ]
