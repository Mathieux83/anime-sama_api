"""Vague 2 point 7: Catalogue/Season must not refetch everything.

Concurrent ``Catalogue.page()`` calls shared no lock, so every caller
issued its own GET despite the cache. ``Season.get_all_pages()`` /
``episodes()`` had neither lock nor cache and shared the mutable
``_api_rows`` dict across concurrent calls, so each call refetched the
nine language pages and could read another call's rows.
"""

import asyncio
import json

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.season import EpisodeDataUnavailableError, Season

pytest_plugins = ("pytest_asyncio",)

CATALOGUE_URL = "https://example.test/catalogue/test/"
SEASON_URL = "https://example.test/catalogue/test/saison1/"
LANG_COUNT = 9


def make_html():
    declarations = [
        f"var eps1 = {json.dumps(['lien:101', 'lien:102'])};",
        'var epsJeton = "fixture-token";',
        "var epsOrdreFinal = true;",
    ]
    return (
        '<script data-source="bdd">'
        + "".join(declarations)
        + "</script>"
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


@pytest.mark.asyncio
async def test_catalogue_page_concurrent_calls_fetch_once():
    requests = []

    async def handler(request):
        requests.append(request)
        await asyncio.sleep(0.05)
        return httpx.Response(200, text="<html>page</html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(CATALOGUE_URL, client=client)
        pages = await asyncio.gather(*(catalogue.page() for _ in range(5)))
        assert pages == ["<html>page</html>"] * 5
        assert await catalogue.page() == "<html>page</html>"
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_season_episodes_concurrent_and_sequential_fetch_once():
    requests = []

    async def handler(request):
        requests.append(request.url.path)
        await asyncio.sleep(0.02)
        if request.url.path.endswith("/vostfr/"):
            return httpx.Response(200, text=make_html())
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        results = await asyncio.gather(*(season.episodes() for _ in range(3)))
        assert [[e.name for e in eps] for eps in results] == [
            ["Episode 1", "Episode 2"]
        ] * 3
        assert len(requests) == LANG_COUNT
        episodes = await season.episodes()
        assert [e.name for e in episodes] == ["Episode 1", "Episode 2"]
        assert len(requests) == LANG_COUNT
        await season.episodes(refresh=True)
        assert len(requests) == 2 * LANG_COUNT


@pytest.mark.asyncio
async def test_season_get_all_pages_cached_until_refresh():
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.url.path.endswith("/vostfr/"):
            return httpx.Response(200, text=make_html())
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        pages = await season.get_all_pages()
        assert [page.lang_id for page in pages] == ["vostfr"]
        pages.clear()
        again = await season.get_all_pages()
        assert [page.lang_id for page in again] == ["vostfr"]
        assert len(requests) == LANG_COUNT
        await season.get_all_pages(refresh=True)
        assert len(requests) == 2 * LANG_COUNT


@pytest.mark.asyncio
async def test_season_failure_is_not_cached_and_refresh_failure_invalidates():
    available = False
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if available and request.url.path.endswith("/vostfr/"):
            return httpx.Response(200, text=make_html())
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        with pytest.raises(EpisodeDataUnavailableError):
            await season.episodes()
        available = True
        assert len(await season.episodes()) == 2
        assert len(requests) == 2 * LANG_COUNT
        available = False
        with pytest.raises(EpisodeDataUnavailableError):
            await season.episodes(refresh=True)
        with pytest.raises(EpisodeDataUnavailableError):
            await season.episodes()
        assert len(requests) == 4 * LANG_COUNT
