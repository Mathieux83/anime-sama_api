"""Tour 4 vague 1 point 3: deep JSON must surface as LinkError.

20_000 nested brackets made json raise RecursionError, escaping
parse_page / the API parser and breaking Season language isolation
(it only catches LinkError).
"""

import httpx
import pytest

from anime_sama_api.link_resolver import LinkError, LinkResolver, parse_page
from anime_sama_api.season import Season

DEEP = "[" * 20_000 + "]" * 20_000
TRAPPED = f'<script data-source="bdd">var eps1={DEEP};var epsJeton="t";</script>'
VALID = '<script data-source="bdd">var eps1=["lien:101"];var epsJeton="t";</script>'


def test_parse_page_deep_eps_raises_link_error():
    with pytest.raises(LinkError):
        parse_page(TRAPPED)


@pytest.mark.asyncio
async def test_deep_api_payload_raises_link_error():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, text='{"u":' + DEEP + "}")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        resolver = LinkResolver(client, "https://example.test/saison1/vostfr/")
        resolver.data = parse_page(VALID)
        with pytest.raises(LinkError):
            await resolver.resolve("lien:101")
    assert calls == 1


@pytest.mark.asyncio
async def test_season_isolates_trapped_language():
    def handler(request):
        if request.url.path.endswith("/vf/"):
            return httpx.Response(200, text=TRAPPED)
        if request.url.path.endswith("/vostfr/"):
            return httpx.Response(200, text=VALID)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        season = Season("https://example.test/catalogue/test/saison1/", client=client)
        pages = await season.get_all_pages()
    assert [page.lang_id for page in pages] == ["vostfr"]
