"""Tour 3 vague 2 point 13: catalogue client/cache lifecycle.

A definitive page failure used to be remembered forever with no way
to refetch (unlike ``Season.episodes(refresh=...)``), and closing the
owning ``AnimeSama`` made a search-issued catalogue raise httpx's raw
``RuntimeError`` on its next fetch. ``Catalogue.page()`` and
``seasons()`` now accept ``refresh=True`` at parity with seasons, and
a fetch on a closed shared client raises ``SiteRequestError``.
"""

import httpx
import pytest

from anime_sama_api import AnimeSama, Catalogue, SiteRequestError, site_http

SITE_URL = "https://example.test/"
CATALOGUE_URL = "https://example.test/catalogue/alpha/"


def _page_html(season: str) -> str:
    return (
        "<html><body><script>"
        f'panneauAnime("{season}", "saison1/vostfr");'
        "</script></body></html>"
    )


class _ScriptedSite:
    """MockTransport handler replaying (status, text) steps, counting GETs."""

    def __init__(self, steps: list[tuple[int, str]]) -> None:
        self.steps = steps
        self.gets = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.gets += 1
        status, text = self.steps[min(self.gets - 1, len(self.steps) - 1)]
        return httpx.Response(status, text=text)


@pytest.mark.asyncio
async def test_page_refresh_refetches_after_definitive_404() -> None:
    site = _ScriptedSite([(404, "gone"), (200, _page_html("Saison 1"))])
    async with httpx.AsyncClient(transport=httpx.MockTransport(site)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client)

        with pytest.raises(SiteRequestError) as first:
            await catalogue.page()
        assert first.value.status_code == 404
        # Remembered without a new GET while refresh is not asked.
        with pytest.raises(SiteRequestError):
            await catalogue.page()
        assert site.gets == 1

        assert await catalogue.page(refresh=True) == _page_html("Saison 1")
        assert site.gets == 2
        # The refreshed page replaces the remembered error in cache.
        assert await catalogue.page() == _page_html("Saison 1")
        assert site.gets == 2


@pytest.mark.asyncio
async def test_cached_page_without_refresh_issues_no_get() -> None:
    site = _ScriptedSite([(200, "v1"), (200, "v2")])
    async with httpx.AsyncClient(transport=httpx.MockTransport(site)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client)

        assert await catalogue.page() == "v1"
        assert await catalogue.page() == "v1"
        assert site.gets == 1

        assert await catalogue.page(refresh=True) == "v2"
        assert site.gets == 2
        assert await catalogue.page() == "v2"
        assert site.gets == 2


@pytest.mark.asyncio
async def test_failed_refresh_replaces_stale_cache() -> None:
    site = _ScriptedSite(
        [(200, _page_html("Saison 1")), (404, "gone"), (200, _page_html("Saison 2"))]
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(site)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client)

        assert await catalogue.page() == _page_html("Saison 1")
        with pytest.raises(SiteRequestError):
            await catalogue.page(refresh=True)
        # The stale page is gone: the definitive error is what is
        # remembered now, still without a new GET.
        with pytest.raises(SiteRequestError):
            await catalogue.page()
        assert site.gets == 2

        assert await catalogue.page(refresh=True) == _page_html("Saison 2")
        assert site.gets == 3


@pytest.mark.asyncio
async def test_seasons_refresh_parity() -> None:
    site = _ScriptedSite([(200, _page_html("Saison 1")), (200, _page_html("Saison 2"))])
    async with httpx.AsyncClient(transport=httpx.MockTransport(site)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client)

        assert [season.name for season in await catalogue.seasons()] == ["Saison 1"]
        assert [season.name for season in await catalogue.seasons()] == ["Saison 1"]
        assert site.gets == 1

        refreshed = await catalogue.seasons(refresh=True)
        assert [season.name for season in refreshed] == ["Saison 2"]
        assert site.gets == 2


@pytest.mark.asyncio
async def test_closed_parent_raises_typed_error_not_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = (
        '<div class="as-carte" data-url="/catalogue/alpha/" '
        'data-nom="Alpha" data-img="https://example.test/alpha.jpg">'
        "<h3>Alpha</h3></div>"
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/catalogue/alpha/":
            return httpx.Response(200, text=_page_html("Saison 1"))
        return httpx.Response(200, text=f"<html><body>{card}</body></html>")

    def fake_internal_client(**_kwargs: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(site_http, "make_internal_client", fake_internal_client)

    parent = AnimeSama(SITE_URL)
    (catalogue,) = await parent.search("alpha")
    await parent.aclose()

    with pytest.raises(SiteRequestError, match="closed"):
        await catalogue.page()
    with pytest.raises(SiteRequestError, match="closed"):
        await catalogue.seasons(refresh=True)
