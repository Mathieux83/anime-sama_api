"""Offline resilience tests for site URL resolution and resilient GETs."""

import inspect
import json
import tomllib
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from importlib import metadata
from pathlib import Path

import httpx
import pytest

import anime_sama_api
from anime_sama_api import SiteRequestError as ExportedSiteRequestError
from anime_sama_api import site_http, top_level
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.site_http import (
    SiteRequestError,
    get_with_retries,
    make_internal_client,
)
from anime_sama_api.top_level import AnimeSama, find_site_url
from tests.helpers import make_sleep_recorder

pytest_plugins = ("pytest_asyncio",)


@pytest.mark.asyncio
async def test_get_with_retries_recovers_from_520():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(520, text="origin error")
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await get_with_retries(
            client, "https://example.test/page", sleep=fake_sleep
        )

    assert response.status_code == 200
    assert response.text == "ok"
    assert len(requests) == 2
    assert delays == [0.5]


@pytest.mark.asyncio
async def test_get_with_retries_recovers_from_timeout():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await get_with_retries(
            client, "https://example.test/page", sleep=fake_sleep
        )

    assert response.status_code == 200
    assert len(requests) == 2
    assert delays == [0.5]


@pytest.mark.asyncio
async def test_get_with_retries_raises_after_persistent_500():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(500, text="server error")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError) as excinfo:
            await get_with_retries(
                client, "https://example.test/page", sleep=fake_sleep
            )

    assert isinstance(excinfo.value, httpx.HTTPError)
    assert "500" in str(excinfo.value)
    assert len(requests) == 3
    assert delays == [0.5, 1.0]


@pytest.mark.asyncio
async def test_get_with_retries_raises_after_persistent_timeout():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        raise httpx.ConnectTimeout("connect timed out", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError) as excinfo:
            await get_with_retries(
                client, "https://example.test/page", sleep=fake_sleep
            )

    assert excinfo.value.request is not None
    assert str(excinfo.value.request.url) == "https://example.test/page"
    assert len(requests) == 3
    assert delays == [0.5, 1.0]


@pytest.mark.asyncio
async def test_get_with_retries_error_message_names_empty_transport_error():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        raise httpx.ReadTimeout("", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError) as excinfo:
            await get_with_retries(
                client, "https://example.test/page", sleep=fake_sleep
            )

    assert "ReadTimeout" in str(excinfo.value)
    assert "()" not in str(excinfo.value)


@pytest.mark.asyncio
async def test_get_with_retries_returns_404_without_retry():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(404, text="not found")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await get_with_retries(
            client, "https://example.test/missing", sleep=fake_sleep
        )

    assert response.status_code == 404
    assert len(requests) == 1
    assert delays == []


PROVIDER_PAGE = '<a href="https://anime-sama.to/">Accéder à Anime-Sama</a>'
TRANSFER_PAGE = (
    "<html><body>Transfert vers anime-sama.tv"
    '<script>var destination = "https://anime-sama.tv/";</script>'
    "</body></html>"
)
HOMEPAGE = (
    "<html><head><title>Anime-Sama</title></head>"
    '<body><a href="/catalogue/">Catalogue</a></body></html>'
)
MAINTENANCE_PAGE = (
    "<html><body>Site en maintenance, temporairement indisponible</body></html>"
)


def make_chain_handler(
    *, transfer_failures=0, provider_status=200, provider_page=None, site_page=HOMEPAGE
):
    requests = []
    state = {"transfer_hits": 0}

    def handler(request):
        requests.append(request)
        host = request.url.host
        path = request.url.path
        if host == "anime-sama.pw":
            if provider_status != 200:
                return httpx.Response(provider_status, text="provider down")
            return httpx.Response(200, text=provider_page or PROVIDER_PAGE)
        if host == "anime-sama.to" and path == "/":
            return httpx.Response(
                302, headers={"Location": "https://anime-sama.to/transfert/"}
            )
        if host == "anime-sama.to" and path == "/transfert/":
            state["transfer_hits"] += 1
            if state["transfer_hits"] <= transfer_failures:
                return httpx.Response(520, text="origin error")
            return httpx.Response(200, text=TRANSFER_PAGE)
        if host == "anime-sama.tv":
            return httpx.Response(200, text=site_page)
        return httpx.Response(404, text="unknown host")

    return handler, requests, state


@pytest.mark.asyncio
async def test_find_site_url_recovers_from_520_on_transfer_hop(tmp_path):
    _delays, fake_sleep = make_sleep_recorder()
    handler, _requests, state = make_chain_handler(transfer_failures=1)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(
            client,
            cache_path=tmp_path / "last_site_url.json",
            sleep=fake_sleep,
        )

    assert url == "https://anime-sama.tv/"
    assert state["transfer_hits"] == 2


def write_cache(path, url):
    path.write_text(
        json.dumps({"url": url, "resolved_at": "2026-12-19T12:00:00+00:00"}),
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_find_site_url_falls_back_to_valid_cache(tmp_path):
    _delays, fake_sleep = make_sleep_recorder()
    cache_path = tmp_path / "last_site_url.json"
    write_cache(cache_path, "https://anime-sama.tv/")
    handler, requests, _state = make_chain_handler(provider_status=500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(client, cache_path=cache_path, sleep=fake_sleep)

    assert url == "https://anime-sama.tv/"
    # The cached URL must be revalidated before being returned.
    assert any(request.url.host == "anime-sama.tv" for request in requests)


@pytest.mark.asyncio
async def test_find_site_url_returns_none_without_cache(tmp_path):
    _delays, fake_sleep = make_sleep_recorder()
    handler, _requests, _state = make_chain_handler(provider_status=500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(
            client, cache_path=tmp_path / "last_site_url.json", sleep=fake_sleep
        )

    assert url is None


@pytest.mark.asyncio
async def test_find_site_url_writes_cache_after_successful_resolution(tmp_path):
    _delays, fake_sleep = make_sleep_recorder()
    cache_path = tmp_path / "nested" / "last_site_url.json"
    handler, _requests, _state = make_chain_handler()

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(client, cache_path=cache_path, sleep=fake_sleep)

    assert url == "https://anime-sama.tv/"
    data = json.loads(cache_path.read_text(encoding="utf-8"))
    assert data["url"] == "https://anime-sama.tv/"
    assert data["resolved_at"]


@pytest.mark.asyncio
async def test_find_site_url_rejects_cache_pointing_to_non_homepage(tmp_path):
    _delays, fake_sleep = make_sleep_recorder()
    cache_path = tmp_path / "last_site_url.json"
    write_cache(cache_path, "https://anime-sama.tv/")
    handler, _requests, _state = make_chain_handler(
        provider_status=500, site_page="<html><body>parked domain</body></html>"
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(client, cache_path=cache_path, sleep=fake_sleep)

    assert url is None


@pytest.mark.asyncio
async def test_find_site_url_ignores_corrupt_cache(tmp_path):
    _delays, fake_sleep = make_sleep_recorder()
    cache_path = tmp_path / "last_site_url.json"
    cache_path.write_text("{not json", encoding="utf-8")
    handler, _requests, _state = make_chain_handler(provider_status=500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(client, cache_path=cache_path, sleep=fake_sleep)

    assert url is None


@pytest.mark.asyncio
async def test_find_site_url_maintenance_skips_cache_fallback(tmp_path):
    _delays, fake_sleep = make_sleep_recorder()
    cache_path = tmp_path / "last_site_url.json"
    write_cache(cache_path, "https://anime-sama.tv/")
    handler, requests, _state = make_chain_handler(provider_page=MAINTENANCE_PAGE)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(client, cache_path=cache_path, sleep=fake_sleep)

    assert url is None
    assert not any(request.url.host == "anime-sama.tv" for request in requests)


@pytest.mark.asyncio
async def test_find_site_url_accepts_homepage_mentioning_maintenance(tmp_path):
    # A valid homepage may mention maintenance (banner/news) while still
    # serving catalogue links: the catalogue links win.
    _delays, fake_sleep = make_sleep_recorder()
    homepage = (
        "<html><head><title>Anime-Sama</title></head><body>"
        "<p>Maintenance programmée dimanche</p>"
        '<a href="/catalogue/">Catalogue</a>'
        '<a href="/catalogue/one-piece/">One Piece</a>'
        "</body></html>"
    )
    handler, _requests, _state = make_chain_handler(site_page=homepage)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(
            client, cache_path=tmp_path / "last_site_url.json", sleep=fake_sleep
        )

    assert url == "https://anime-sama.tv/"


def test_find_site_url_defaults_to_pw_provider_without_hardcoded_tv():
    parameters = inspect.signature(find_site_url).parameters
    assert parameters["provider_url"].default == "https://anime-sama.pw/"

    resolution_source = inspect.getsource(top_level.find_site_url) + inspect.getsource(
        top_level._resolve_site_url_via_provider
    )
    assert "anime-sama.tv" not in resolution_source
    assert "anime-sama.tv" not in inspect.getsource(site_http)


CATALOGUE_URL = "https://example.test/catalogue/test/"
CATALOGUE_HTML = "<html><body>catalogue page</body></html>"


@pytest.mark.asyncio
async def test_catalogue_page_recovers_from_timeout():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(200, text=CATALOGUE_HTML)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        assert await catalogue.page() == CATALOGUE_HTML
        # A successful fetch is cached: no second GET.
        assert await catalogue.page() == CATALOGUE_HTML

    assert len(requests) == 2


@pytest.mark.asyncio
async def test_catalogue_page_recovers_after_transient_500():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) <= 3:
            return httpx.Response(500, text="server error")
        return httpx.Response(200, text=CATALOGUE_HTML)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError) as first:
            await catalogue.page()
        assert "500" in str(first.value)
        assert len(requests) == 3

        # A transient 500 is not remembered: the next call re-issues a
        # GET and recovers once the site is back.
        assert await catalogue.page() == CATALOGUE_HTML
        assert len(requests) == 4

        # The recovered page is cached: no further GET.
        assert await catalogue.page() == CATALOGUE_HTML
        assert len(requests) == 4


@pytest.mark.asyncio
async def test_catalogue_page_recovers_after_transient_timeouts():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) <= 3:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(200, text=CATALOGUE_HTML)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError):
            await catalogue.page()
        assert len(requests) == 3

        # Transport failures are not remembered either: the next call
        # re-issues a GET and recovers.
        assert await catalogue.page() == CATALOGUE_HTML
        assert len(requests) == 4


@pytest.mark.asyncio
async def test_catalogue_page_404_fails_immediately_and_is_remembered():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(404, text="not found")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="404"):
            await catalogue.page()
        assert len(requests) == 1

        with pytest.raises(SiteRequestError, match="404"):
            await catalogue.page()
        assert len(requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [408, 429])
async def test_catalogue_page_recovers_after_retryable_4xx(status):
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(status, text="retry later")
        return httpx.Response(200, text=CATALOGUE_HTML)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        # The seam retries 408/429 internally: the first page() call
        # already recovers (2 GETs, one backoff sleep).
        assert await catalogue.page() == CATALOGUE_HTML
        assert len(requests) == 2
        assert delays == [0.5]


@pytest.mark.asyncio
async def test_catalogue_page_persistent_429_raises_and_is_not_remembered():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) <= 3:
            return httpx.Response(429, text="slow down")
        return httpx.Response(200, text=CATALOGUE_HTML)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="429"):
            await catalogue.page()
        # The seam exhausted its 3 attempts before returning the 429.
        assert len(requests) == 3

        # A 429 is transient: the next call re-issues a GET and recovers.
        assert await catalogue.page() == CATALOGUE_HTML
        assert len(requests) == 4


@pytest.mark.asyncio
async def test_catalogue_accessors_raise_instead_of_returning_empty_on_failure():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(500, text="server error")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError):
            await catalogue.seasons()
        # Another accessor raises too instead of returning empty; the
        # transient 500 is not remembered, so it re-issues its GETs.
        with pytest.raises(SiteRequestError):
            await catalogue.news()

    assert len(requests) == 6


SITE_URL = "https://example.test/"


def search_card_html(slug, name):
    return (
        f'<div class="as-carte" data-url="/catalogue/{slug}/" '
        f'data-nom="{name}" data-img="https://example.test/{slug}.jpg">'
        f"<h3>{name}</h3></div>"
    )


SEARCH_PAGE_1 = (
    "<html><body>" + search_card_html("alpha", "Alpha") + '<div id="list_pagination">'
    '<a href="/catalogue/?search=test&page=2">2</a></div>' + "</body></html>"
)
SEARCH_PAGE_2 = "<html><body>" + search_card_html("beta", "Beta") + "</body></html>"


def make_search_handler(*, page1_status=200, page2_outcomes=None):
    """page2_outcomes: list of statuses/exceptions consumed per page-2 hit."""
    requests = []
    state = {"page2_hits": 0}
    outcomes = list(page2_outcomes or [200])

    def handler(request):
        requests.append(request)
        if request.url.params.get("page") == "2":
            state["page2_hits"] += 1
            outcome = outcomes[min(state["page2_hits"] - 1, len(outcomes) - 1)]
            if outcome == "timeout":
                raise httpx.ReadTimeout("timed out", request=request)
            if outcome == 200:
                return httpx.Response(200, text=SEARCH_PAGE_2)
            return httpx.Response(outcome, text="page 2 error")
        if page1_status != 200:
            return httpx.Response(page1_status, text="page 1 error")
        return httpx.Response(200, text=SEARCH_PAGE_1)

    return handler, requests, state


@pytest.mark.asyncio
async def test_search_recovers_from_timeout_on_page_2():
    _delays, fake_sleep = make_sleep_recorder()
    handler, _requests, state = make_search_handler(page2_outcomes=["timeout", 200])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        results = await anime_sama.search("test")

    assert [catalogue.name for catalogue in results] == ["Alpha", "Beta"]
    assert state["page2_hits"] == 2


@pytest.mark.asyncio
async def test_search_skips_page_2_after_persistent_500(caplog):
    _delays, fake_sleep = make_sleep_recorder()
    handler, _requests, state = make_search_handler(page2_outcomes=[500])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        with caplog.at_level("WARNING", logger="anime_sama_api.top_level"):
            results = await anime_sama.search("test")

    assert [catalogue.name for catalogue in results] == ["Alpha"]
    assert state["page2_hits"] == 3
    assert any("page 2" in record.message for record in caplog.records)


@pytest.mark.asyncio
async def test_search_raises_clear_error_on_persistent_page_1_500():
    _delays, fake_sleep = make_sleep_recorder()
    handler, requests, _state = make_search_handler(page1_status=500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="500"):
            await anime_sama.search("test")

    assert len(requests) == 3


@pytest.mark.asyncio
async def test_search_raises_clear_error_on_page_1_404():
    _delays, fake_sleep = make_sleep_recorder()
    handler, requests, _state = make_search_handler(page1_status=404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="404"):
            await anime_sama.search("test")

    assert len(requests) == 1


@pytest.mark.asyncio
async def test_search_iter_skips_page_2_on_404():
    _delays, fake_sleep = make_sleep_recorder()
    handler, _requests, state = make_search_handler(page2_outcomes=[404])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        results = [catalogue async for catalogue in anime_sama.search_iter("test")]

    assert [catalogue.name for catalogue in results] == ["Alpha"]
    assert state["page2_hits"] == 1


@pytest.mark.asyncio
async def test_search_returns_empty_when_page_has_no_catalogue_card():
    _delays, fake_sleep = make_sleep_recorder()
    # Legacy-shaped markup without any as-carte card: the removed regex
    # fallback would have matched this, card parsing must yield nothing.
    legacy_page = (
        "<html><body>\n"
        '<a href="https://example.test/catalogue/legacy/">\n'
        '<img src="https://example.test/legacy.jpg">\n'
        '<h2 class="title">Legacy\n</h2>\n'
        '<p class="alt">Legacy Alt\n</p>\n'
        '<div class="genre-tags"><span>Action</span></div>\n'
        '<p class="types">Anime\n</p>\n'
        '<div class="lang-flags"><span title="vf"></span></div>\n'
        "</a></body></html>"
    )
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, text=legacy_page)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        results = await anime_sama.search("legacy")

    assert results == []
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_new_episodes_raises_on_persistent_homepage_500():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(500, text="server error")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="500"):
            await anime_sama.new_episodes()

    assert len(requests) == 3


@pytest.mark.asyncio
async def test_new_episodes_raises_on_homepage_404():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(404, text="not found")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="404"):
            await anime_sama.new_episodes()

    assert len(requests) == 1


@pytest.mark.asyncio
async def test_new_episodes_raises_on_homepage_redirect_without_location():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(302, text="redirect-body")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="302"):
            await anime_sama.new_episodes()
        # The redirect body is never treated as the homepage: the
        # next call re-issues a GET and raises again.
        with pytest.raises(SiteRequestError, match="302"):
            await anime_sama.new_episodes()

    assert len(requests) == 2


@pytest.mark.asyncio
async def test_new_episodes_returns_empty_when_section_missing():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        return httpx.Response(200, text="<html><body>no sections here</body></html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        assert await anime_sama.new_episodes() == []


@pytest.mark.asyncio
async def test_get_with_retries_raises_site_error_when_transport_error_has_no_request():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        raise httpx.HTTPError("boom")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError, match="boom"):
            await get_with_retries(
                client, "https://example.test/page", sleep=fake_sleep
            )


def test_error_for_response_never_shows_query_string():
    request = httpx.Request(
        "GET", "https://example.test/api/lien.php?j=secret-token&l=12"
    )
    error = site_http.error_for_response(
        httpx.Response(404, text="not found", request=request)
    )
    redirect = site_http.error_for_response(
        httpx.Response(
            302,
            headers={"Location": "https://example.test/api/lien.php?j=secret-token"},
            text="redirect-body",
            request=request,
        )
    )

    for message in (str(error), str(redirect)):
        assert "secret-token" not in message
        assert "j=" not in message
        assert "https://example.test/api/lien.php" in message


def test_error_for_response_without_request_does_not_crash():
    error = site_http.error_for_response(httpx.Response(404, text="not found"))

    assert isinstance(error, SiteRequestError)
    assert "404" in str(error)


def test_error_for_response_redirect_names_location_and_find_site_url():
    error = site_http.error_for_response(
        httpx.Response(
            302,
            headers={"Location": "https://new.example.test/catalogue/test/"},
            text="redirect-body",
        )
    )

    assert isinstance(error, SiteRequestError)
    assert "302" in str(error)
    assert "https://new.example.test/catalogue/test/" in str(error)
    assert "find_site_url" in str(error)
    assert "try again later" not in str(error)


def test_error_for_response_redirect_without_location_suggests_find_site_url():
    error = site_http.error_for_response(httpx.Response(302, text="redirect-body"))

    assert isinstance(error, SiteRequestError)
    assert "302" in str(error)
    assert "find_site_url" in str(error)
    assert "try again later" not in str(error)


def test_error_for_response_definitive_404_does_not_suggest_retrying():
    error = site_http.error_for_response(httpx.Response(404, text="not found"))

    assert "404" in str(error)
    assert "try again later" not in str(error)


def test_error_for_response_transient_429_still_suggests_retrying():
    error = site_http.error_for_response(httpx.Response(429, text="slow down"))

    assert "429" in str(error)
    assert "try again later" in str(error)


def test_error_for_response_304_without_location_does_not_claim_a_redirect():
    error = site_http.error_for_response(httpx.Response(304))

    assert "304" in str(error)
    assert "redirect" not in str(error)
    assert "find_site_url" in str(error)
    assert "try again later" not in str(error)


@pytest.mark.asyncio
async def test_get_with_retries_rejects_zero_attempts():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="attempts"):
            await get_with_retries(
                client, "https://example.test/page", attempts=0, sleep=fake_sleep
            )


@pytest.mark.asyncio
async def test_get_with_retries_backoff_reaches_two_seconds_at_four_attempts():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(500, text="server error")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError, match="500"):
            await get_with_retries(
                client, "https://example.test/page", attempts=4, sleep=fake_sleep
            )

    assert len(requests) == 4
    assert delays == [0.5, 1.0, 2.0]


@pytest.mark.asyncio
async def test_get_with_retries_passes_timeout_to_transport():
    _delays, fake_sleep = make_sleep_recorder()
    timeouts = []

    def handler(request):
        timeouts.append(request.extensions["timeout"])
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await get_with_retries(client, "https://example.test/page", sleep=fake_sleep)
        await get_with_retries(
            client, "https://example.test/page", timeout=3.5, sleep=fake_sleep
        )

    assert timeouts[0] == {
        "connect": 10.0,
        "read": 10.0,
        "write": 10.0,
        "pool": 10.0,
    }
    assert timeouts[1] == {"connect": 3.5, "read": 3.5, "write": 3.5, "pool": 3.5}


def test_site_request_error_is_exported_from_package():
    assert ExportedSiteRequestError is SiteRequestError
    assert "SiteRequestError" in anime_sama_api.__all__
    assert issubclass(ExportedSiteRequestError, httpx.HTTPError)


@pytest.mark.asyncio
async def test_catalogue_failure_is_catchable_as_httpx_http_error():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        return httpx.Response(500, text="server error")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        # Compatibility contract: callers catching httpx.HTTPError keep
        # working on catalogue failures.
        with pytest.raises(httpx.HTTPError):
            await catalogue.page()


@pytest.mark.asyncio
async def test_search_failure_is_catchable_as_httpx_http_error():
    _delays, fake_sleep = make_sleep_recorder()
    handler, _requests, _state = make_search_handler(page1_status=404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(httpx.HTTPError):
            await anime_sama.search("test")


def make_redirecting_catalogue_handler():
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/catalogue/test/":
            return httpx.Response(
                301,
                headers={"Location": "https://example.test/catalogue/test-final/"},
                text="redirect-body",
            )
        return httpx.Response(200, text=CATALOGUE_HTML)

    return handler, requests


@pytest.mark.asyncio
async def test_catalogue_page_follows_redirect_when_client_allows():
    _delays, fake_sleep = make_sleep_recorder()
    handler, requests = make_redirecting_catalogue_handler()

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True
    ) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        assert await catalogue.page() == CATALOGUE_HTML

    assert len(requests) == 2


@pytest.mark.asyncio
async def test_catalogue_page_follows_redirect_with_default_client():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.host == "old.example.test":
            return httpx.Response(
                302,
                headers={"Location": "https://new.example.test/catalogue/test/"},
                text="redirect-body",
            )
        return httpx.Response(200, text=CATALOGUE_HTML)

    # Default client (follow_redirects=False): the library follows the
    # domain migration itself.
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(
            "https://old.example.test/catalogue/test/",
            client=client,
            sleep=fake_sleep,
        )
        assert await catalogue.page() == CATALOGUE_HTML

    assert [request.url.host for request in requests] == [
        "old.example.test",
        "new.example.test",
    ]


@pytest.mark.asyncio
async def test_catalogue_page_raises_on_redirect_without_location():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(302, text="redirect-body")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="302"):
            await catalogue.page()
        # The redirect body is never cached as a page: the next call
        # re-issues a GET and raises again.
        with pytest.raises(SiteRequestError, match="302"):
            await catalogue.page()

    assert len(requests) == 2


@pytest.mark.asyncio
async def test_catalogue_page_redirect_message_names_location_and_find_site_url():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        # 300 is not followed by httpx even with follow_redirects=True,
        # so this exercises the residual-3xx message end to end.
        return httpx.Response(
            300,
            headers={"Location": "https://new.example.test/catalogue/test/"},
            text="redirect-body",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError) as excinfo:
            await catalogue.page()
        with pytest.raises(SiteRequestError):
            await catalogue.page()

    message = str(excinfo.value)
    assert "https://new.example.test/catalogue/test/" in message
    assert "find_site_url" in message
    assert "try again later" not in message
    # A residual 3xx is transient: the second call re-issued a GET.
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_catalogue_page_raises_immediately_on_redirect_loop():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        # The site redirects to itself forever: following the chain
        # exhausts httpx's redirect budget.
        return httpx.Response(302, headers={"Location": str(request.url)})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError) as excinfo:
            await catalogue.page()

    message = str(excinfo.value)
    assert "redirect loop" in message
    assert "find_site_url" in message
    assert "try again later" not in message
    # A single redirect chain (httpx allows 20 follows), never retried:
    # a loop does not heal between attempts.
    assert len(requests) <= 21


@pytest.mark.asyncio
async def test_search_raises_on_redirect_without_location():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(302, text="redirect-body")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="302"):
            await anime_sama.search("test")

    assert len(requests) == 1


@pytest.mark.asyncio
async def test_search_follows_redirect_when_client_allows():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.path == "/catalogue/":
            return httpx.Response(
                301,
                headers={
                    "Location": "https://example.test/catalogue-moved/?search=test"
                },
                text="redirect-body",
            )
        return httpx.Response(200, text=SEARCH_PAGE_2)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True
    ) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        results = await anime_sama.search("test")

    assert [catalogue.name for catalogue in results] == ["Beta"]


@pytest.mark.asyncio
async def test_search_follows_redirect_with_default_client():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.host == "old.example.test":
            return httpx.Response(
                302,
                headers={"Location": "https://new.example.test/catalogue/?search=test"},
                text="redirect-body",
            )
        return httpx.Response(200, text=SEARCH_PAGE_2)

    # Default client: search survives a mid-session domain migration.
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(
            "https://old.example.test/", client=client, sleep=fake_sleep
        )
        results = await anime_sama.search("test")

    assert [catalogue.name for catalogue in results] == ["Beta"]
    assert [request.url.host for request in requests] == [
        "old.example.test",
        "new.example.test",
    ]


@pytest.mark.asyncio
async def test_search_follows_page_2_redirect_with_default_client():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/catalogue-moved/":
            return httpx.Response(200, text=SEARCH_PAGE_2)
        if request.url.params.get("page") == "2":
            return httpx.Response(
                302,
                headers={"Location": "https://example.test/catalogue-moved/?page=2"},
                text="redirect-body",
            )
        return httpx.Response(200, text=SEARCH_PAGE_1)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(SITE_URL, client=client, sleep=fake_sleep)
        results = await anime_sama.search("test")

    # Page 2 is followed, not skipped: both pages contribute results.
    assert [catalogue.name for catalogue in results] == ["Alpha", "Beta"]
    assert len(requests) == 3


HOMEPAGE_WITH_RELEASE = (
    "<html><body><!-- ajouts animes -->"
    '<div class="as-carte" data-url="/catalogue/alpha/" data-nom="Alpha" '
    'data-img="https://example.test/alpha.jpg">'
    '<a class="as-carte-lien" href="/catalogue/alpha/saison1/vostfr/">'
    '<span class="as-badge as-badge-anime">Anime</span>'
    '<img title="VOSTFR">'
    "<h3>Alpha</h3>"
    '<div class="as-carte-info"><span>S1 · Épisode 3</span>'
    '<span class="as-carte-temps">Aujourd&#039;hui · 17:20</span></div>'
    "</a></div></body></html>"
)


@pytest.mark.asyncio
async def test_new_episodes_follows_homepage_redirect_with_default_client():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.host == "old.example.test":
            return httpx.Response(
                302,
                headers={"Location": "https://new.example.test/"},
                text="redirect-body",
            )
        return httpx.Response(200, text=HOMEPAGE_WITH_RELEASE)

    # Default client: new_episodes survives a homepage domain migration.
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        anime_sama = AnimeSama(
            "https://old.example.test/", client=client, sleep=fake_sleep
        )
        episodes = await anime_sama.new_episodes()

    assert [episode.series_name for episode in episodes] == ["Alpha"]
    assert [episode.episode_name for episode in episodes] == ["S1 · Épisode 3"]
    assert [request.url.host for request in requests] == [
        "old.example.test",
        "new.example.test",
    ]


@pytest.mark.asyncio
async def test_find_site_url_cache_write_failure_does_not_break_resolution(tmp_path):
    _delays, fake_sleep = make_sleep_recorder()
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where a directory is expected", encoding="utf-8")
    cache_path = blocker / "last_site_url.json"
    handler, _requests, _state = make_chain_handler()

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(client, cache_path=cache_path, sleep=fake_sleep)

    assert url == "https://anime-sama.tv/"
    assert not cache_path.exists()


@pytest.mark.asyncio
async def test_find_site_url_falls_back_to_cache_when_chain_hop_returns_404(tmp_path):
    _delays, fake_sleep = make_sleep_recorder()
    cache_path = tmp_path / "last_site_url.json"
    write_cache(cache_path, "https://anime-sama.tv/")
    requests = []

    def handler(request):
        requests.append(request)
        host = request.url.host
        if host == "anime-sama.pw":
            return httpx.Response(200, text=PROVIDER_PAGE)
        if host == "anime-sama.to":
            return httpx.Response(404, text="gone")
        if host == "anime-sama.tv":
            return httpx.Response(200, text=HOMEPAGE)
        return httpx.Response(404, text="unknown host")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(client, cache_path=cache_path, sleep=fake_sleep)

    assert url == "https://anime-sama.tv/"
    assert any(request.url.host == "anime-sama.tv" for request in requests)


@pytest.mark.asyncio
async def test_find_site_url_rewrites_cache_when_revalidation_redirects(tmp_path):
    _delays, fake_sleep = make_sleep_recorder()
    cache_path = tmp_path / "last_site_url.json"
    write_cache(cache_path, "https://anime-sama.old/")

    def handler(request):
        host = request.url.host
        if host == "anime-sama.pw":
            return httpx.Response(500, text="provider down")
        if host == "anime-sama.old":
            return httpx.Response(302, headers={"Location": "https://anime-sama.tv/"})
        if host == "anime-sama.tv":
            return httpx.Response(200, text=HOMEPAGE)
        return httpx.Response(404, text="unknown host")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(client, cache_path=cache_path, sleep=fake_sleep)

    assert url == "https://anime-sama.tv/"
    data = json.loads(cache_path.read_text(encoding="utf-8"))
    assert data["url"] == "https://anime-sama.tv/"


# --- Seam retries: 408/429, Retry-After, TransportError ---


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [408, 429])
async def test_get_with_retries_honors_retry_after_seconds(status):
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(
                status, headers={"Retry-After": "1"}, text="retry later"
            )
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await get_with_retries(
            client, "https://example.test/page", sleep=fake_sleep
        )

    assert response.status_code == 200
    assert len(requests) == 2
    assert delays == [1.0]


@pytest.mark.asyncio
async def test_get_with_retries_returns_429_after_exhausting_retries():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(429, headers={"Retry-After": "2"}, text="slow down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await get_with_retries(
            client, "https://example.test/page", sleep=fake_sleep
        )

    # An exhausted 429 is returned, not raised: callers keep their
    # own 429 semantics.
    assert response.status_code == 429
    assert len(requests) == 3
    assert delays == [2.0, 2.0]


@pytest.mark.asyncio
async def test_get_with_retries_clamps_retry_after_to_thirty_seconds():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, headers={"Retry-After": "60"}, text="slow")
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await get_with_retries(
            client, "https://example.test/page", sleep=fake_sleep
        )

    assert response.status_code == 200
    assert delays == [30.0]


@pytest.mark.asyncio
async def test_get_with_retries_parses_retry_after_http_date():
    delays, fake_sleep = make_sleep_recorder()
    requests = []
    # Fixed injected clock: the expected delay is exact, with no
    # dependence on the wall clock or second truncation.
    fixed_now = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
    retry_at = format_datetime(fixed_now + timedelta(seconds=3), usegmt=True)

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, headers={"Retry-After": retry_at}, text="slow")
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await get_with_retries(
            client,
            "https://example.test/page",
            sleep=fake_sleep,
            now=lambda: fixed_now,
        )

    assert response.status_code == 200
    assert delays == [3.0]


@pytest.mark.asyncio
async def test_get_with_retries_retry_after_past_date_means_no_wait():
    delays, fake_sleep = make_sleep_recorder()
    requests = []
    fixed_now = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
    retry_at = format_datetime(fixed_now - timedelta(seconds=10), usegmt=True)

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(408, headers={"Retry-After": retry_at}, text="slow")
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await get_with_retries(
            client,
            "https://example.test/page",
            sleep=fake_sleep,
            now=lambda: fixed_now,
        )

    assert response.status_code == 200
    assert delays == [0.0]


@pytest.mark.asyncio
async def test_get_with_retries_invalid_retry_after_falls_back_to_backoff():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, headers={"Retry-After": "soon"}, text="slow")
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await get_with_retries(
            client, "https://example.test/page", sleep=fake_sleep
        )

    assert response.status_code == 200
    assert delays == [0.5]


@pytest.mark.asyncio
async def test_get_with_retries_429_without_header_uses_backoff():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) <= 2:
            return httpx.Response(429, text="slow down")
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await get_with_retries(
            client, "https://example.test/page", sleep=fake_sleep
        )

    assert response.status_code == 200
    assert len(requests) == 3
    assert delays == [0.5, 1.0]


@pytest.mark.asyncio
async def test_get_with_retries_single_attempt_returns_429_immediately():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(429, headers={"Retry-After": "5"}, text="slow down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await get_with_retries(
            client, "https://example.test/page", attempts=1, sleep=fake_sleep
        )

    assert response.status_code == 429
    assert len(requests) == 1
    assert delays == []


@pytest.mark.asyncio
async def test_get_with_retries_does_not_retry_non_transport_http_error():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        raise httpx.HTTPError("boom")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError, match="boom"):
            await get_with_retries(
                client, "https://example.test/page", sleep=fake_sleep
            )

    # Only TransportError is retried; a plain HTTPError fails at once.
    assert len(requests) == 1
    assert delays == []


@pytest.mark.asyncio
async def test_get_with_retries_timeout_none_uses_client_timeout():
    _delays, fake_sleep = make_sleep_recorder()
    timeouts = []

    def handler(request):
        timeouts.append(request.extensions["timeout"])
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), timeout=7.0
    ) as client:
        await get_with_retries(
            client, "https://example.test/page", timeout=None, sleep=fake_sleep
        )

    assert timeouts == [{"connect": 7.0, "read": 7.0, "write": 7.0, "pool": 7.0}]


@pytest.mark.asyncio
async def test_get_with_retries_passes_headers():
    _delays, fake_sleep = make_sleep_recorder()
    seen = []

    def handler(request):
        seen.append(request.headers.get("referer"))
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await get_with_retries(
            client,
            "https://example.test/page",
            headers={"Referer": "https://example.test/from/"},
            sleep=fake_sleep,
        )

    assert seen == ["https://example.test/from/"]


def pyproject_version():
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    with pyproject.open("rb") as handle:
        return str(tomllib.load(handle)["project"]["version"])


@pytest.mark.asyncio
async def test_make_internal_client_sets_user_agent_and_timeout():
    client = make_internal_client()
    try:
        try:
            expected_version = metadata.version("anime-sama-cli-api")
        except metadata.PackageNotFoundError:
            expected_version = pyproject_version()
        assert client.headers["user-agent"] == f"anime-sama-cli-api/{expected_version}"
        assert client.timeout == httpx.Timeout(10.0)
        assert client.follow_redirects is False
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_make_internal_client_cli_settings_keep_user_agent():
    # The CLI builds its client through this helper with a 30 s
    # timeout and redirect following; the project User-Agent must
    # survive those settings.
    client = make_internal_client(timeout=30.0, follow_redirects=True)
    try:
        assert client.headers["user-agent"].startswith("anime-sama-cli-api/")
        assert client.timeout == httpx.Timeout(30.0)
        assert client.follow_redirects is True
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_make_internal_client_version_falls_back_to_pyproject(monkeypatch):
    # Without installed metadata (source checkout), the version comes
    # from pyproject.toml: a bump edits that single file.
    def missing_metadata(name):
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(metadata, "version", missing_metadata)
    client = make_internal_client()
    try:
        assert (
            client.headers["user-agent"] == f"anime-sama-cli-api/{pyproject_version()}"
        )
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_anime_sama_owned_client_has_user_agent_and_closes():
    anime_sama = AnimeSama(SITE_URL)
    assert anime_sama.client.headers["user-agent"].startswith("anime-sama-cli-api/")
    assert anime_sama.client.timeout == httpx.Timeout(10.0)
    await anime_sama.aclose()
    assert anime_sama.client.is_closed


@pytest.mark.asyncio
async def test_anime_sama_context_manager_closes_owned_client():
    async with AnimeSama(SITE_URL) as anime_sama:
        assert not anime_sama.client.is_closed
    assert anime_sama.client.is_closed


@pytest.mark.asyncio
async def test_anime_sama_does_not_close_injected_client():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200))
    ) as client:
        anime_sama = AnimeSama(SITE_URL, client=client)
        await anime_sama.aclose()
        assert not client.is_closed


@pytest.mark.asyncio
async def test_catalogue_owned_client_has_user_agent_and_closes():
    catalogue = Catalogue(CATALOGUE_URL)
    assert catalogue.client.headers["user-agent"].startswith("anime-sama-cli-api/")
    async with catalogue:
        assert not catalogue.client.is_closed
    assert catalogue.client.is_closed


@pytest.mark.asyncio
async def test_catalogue_does_not_close_injected_client():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200))
    ) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client)
        await catalogue.aclose()
        assert not client.is_closed
