"""Rescan point 12: AnimeSama must guarantee a trailing slash on site_url.

The search fetch builds f"{site_url}catalogue/" (top_level.py:604): a
site_url without a trailing slash ("https://example.test") produced
"https://example.testcatalogue/". The constructor normalizes it;
find_site_url is unchanged.
"""

import httpx
import pytest

from anime_sama_api.top_level import AnimeSama


@pytest.mark.asyncio
@pytest.mark.parametrize("site_url", ["https://example.test", "https://example.test/"])
async def test_site_url_always_ends_with_slash(site_url):
    transport = httpx.MockTransport(lambda request: httpx.Response(200))
    async with httpx.AsyncClient(transport=transport) as client:
        api = AnimeSama(site_url, client=client)
    assert api.site_url == "https://example.test/"


@pytest.mark.asyncio
@pytest.mark.parametrize("site_url", ["https://example.test", "https://example.test/"])
async def test_search_catalogue_url_with_or_without_trailing_slash(site_url):
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, text="<html><body></body></html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = await AnimeSama(site_url, client=client).search("test")

    assert results == []
    assert requested == ["https://example.test/catalogue/?search=test"]
