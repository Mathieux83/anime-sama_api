"""Revue 3 point 2: no cleartext request on an https->http downgrade.

Catalogue, season-language, search and homepage fetches used to let
httpx follow redirects and only refused adoption afterwards, so the
downgraded http GET had already been issued. They now follow hops
manually (the shared helper ``find_site_url`` already used) and refuse
*before* any http request to a host already reached over https in the
same chain -- including a downgrade laundered through another host.
A cross-host http target is a new origin and stays allowed/adopted,
exactly like ``find_site_url``. The recording transport proves which
URLs were actually requested.
"""

import json
from datetime import datetime

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.season import Season
from anime_sama_api.site_http import SiteRequestError
from anime_sama_api.top_level import AnimeSama, find_site_url
from tests.helpers import make_sleep_recorder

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


def recording_client(handler):
    """MockTransport client recording every requested URL, in order."""
    requested: list[str] = []

    def recording(request):
        requested.append(str(request.url))
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(recording))
    return client, requested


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
