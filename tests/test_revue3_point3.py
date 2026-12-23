"""Revue 3 point 3: closed shared client, converted in the seam.

Closing the owning ``AnimeSama`` closes the client shared with the
catalogues/seasons/resolvers it issued. Only ``Catalogue.page()``
converted httpx's raw ``RuntimeError`` to ``SiteRequestError``;
``Season.episodes()``, search and link resolution leaked it, against
the ``site_http`` contract. The conversion now lives in
``get_with_retries`` (pre-check plus a guard for a client closed
mid-flight), so every child fetch raises ``SiteRequestError`` while
cached pages keep being served and unrelated ``RuntimeError``s
propagate unmasked.
"""

import httpx
import pytest

from anime_sama_api import AnimeSama, SiteRequestError, site_http
from anime_sama_api.site_http import get_with_retries
from tests.helpers import make_sleep_recorder

pytest_plugins = ("pytest_asyncio",)

SITE_URL = "https://example.test/"
CATALOGUE_PAGE = (
    "<html><body><script>"
    'panneauAnime("Saison 1", "saison1/vostfr");'
    "</script></body></html>"
)
SEASON_PAGE = (
    '<script data-source="bdd">var eps1 = ["lien:101"];'
    'var epsJeton = "fixture-token"; var epsOrdreFinal = true;</script>'
    "<script>resetListe();\n\tfinirListe(1);\n}</script>"
)
CARD = (
    '<div class="as-carte" data-url="/catalogue/alpha/" '
    'data-nom="Alpha" data-img="https://example.test/alpha.jpg">'
    "<h3>Alpha</h3></div>"
)


def _parent(monkeypatch: pytest.MonkeyPatch) -> AnimeSama:
    """An owning AnimeSama whose internal client hits a mock site."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/catalogue/":
            return httpx.Response(200, text=f"<html><body>{CARD}</body></html>")
        if path == "/catalogue/alpha/":
            return httpx.Response(200, text=CATALOGUE_PAGE)
        if path == "/catalogue/alpha/saison1/vostfr/":
            return httpx.Response(200, text=SEASON_PAGE)
        if path == "/api/lien.php":
            return httpx.Response(200, json={"u": "https://video.test/1"})
        return httpx.Response(404)

    def fake_internal_client(**_kwargs: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(site_http, "make_internal_client", fake_internal_client)
    _delays, fake_sleep = make_sleep_recorder()
    return AnimeSama(SITE_URL, sleep=fake_sleep)


@pytest.mark.asyncio
async def test_closed_parent_season_episodes_raise_site_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = _parent(monkeypatch)
    (catalogue,) = await parent.search("alpha")
    (season,) = await catalogue.seasons()
    await parent.aclose()

    # The cached catalogue page is still served without a GET.
    assert await catalogue.page() == CATALOGUE_PAGE
    with pytest.raises(SiteRequestError, match="closed"):
        await season.episodes()


@pytest.mark.asyncio
async def test_closed_parent_search_and_homepage_raise_site_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = _parent(monkeypatch)
    await parent.aclose()

    with pytest.raises(SiteRequestError, match="closed"):
        await parent.search("alpha")
    with pytest.raises(SiteRequestError, match="closed"):
        await parent.new_episodes()


@pytest.mark.asyncio
async def test_closed_parent_link_resolution_raises_site_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = _parent(monkeypatch)
    (catalogue,) = await parent.search("alpha")
    (season,) = await catalogue.seasons()
    (episode,) = await season.episodes()
    resolver = episode.languages["vostfr"].resolver
    assert resolver is not None
    await parent.aclose()

    with pytest.raises(SiteRequestError, match="closed"):
        await resolver.resolve("lien:101")


@pytest.mark.asyncio
async def test_get_with_retries_closed_client_issues_no_get() -> None:
    gets = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal gets
        gets += 1
        return httpx.Response(200, text="ok")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await client.aclose()
    with pytest.raises(SiteRequestError, match="closed"):
        await get_with_retries(client, "https://example.test/page")
    assert gets == 0


@pytest.mark.asyncio
async def test_get_with_retries_converts_closed_runtime_error() -> None:
    # The client reports open but httpx raises its closed-client
    # RuntimeError anyway (closed between the pre-check and the send).
    def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("Cannot send a request, as the client has been closed.")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError, match="closed") as excinfo:
            await get_with_retries(client, "https://example.test/page")
    assert isinstance(excinfo.value.__cause__, RuntimeError)


@pytest.mark.asyncio
async def test_get_with_retries_client_closed_during_retry() -> None:
    gets = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal gets
        gets += 1
        return httpx.Response(500, text="server error")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def closing_sleep(_delay: float) -> None:
        await client.aclose()

    with pytest.raises(SiteRequestError, match="closed"):
        await get_with_retries(client, "https://example.test/page", sleep=closing_sleep)
    assert gets == 1


@pytest.mark.asyncio
async def test_get_with_retries_does_not_mask_other_runtime_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("unrelated boom")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RuntimeError, match="unrelated boom") as excinfo:
            await get_with_retries(client, "https://example.test/page")
    assert excinfo.value.__class__ is RuntimeError
