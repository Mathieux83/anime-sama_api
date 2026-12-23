"""Tour 4 vague 2 point 12: LinkResolver single-flight + atomic load."""

import asyncio

import httpx
import pytest

from anime_sama_api.link_resolver import LinkError, LinkResolver, parse_page

PAGE_URL = "https://example.test/saison1/vostfr/"
HTML = (
    '<script data-source="bdd">var eps1 = ["lien:11", "lien:12"];'
    ' var epsJeton = "fresh-token"; var epsOrdreFinal = true;</script>'
)


async def _no_sleep(_delay: float) -> None:
    return None


def _resolver(client: httpx.AsyncClient) -> LinkResolver:
    resolver = LinkResolver(client, PAGE_URL, sleep=_no_sleep)
    resolver.data = parse_page(HTML)
    return resolver


@pytest.mark.asyncio
async def test_ten_concurrent_resolves_of_same_lien_make_one_api_call():
    api_requests = []

    class SlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            api_requests.append(request)
            await asyncio.sleep(0.05)
            return httpx.Response(
                200, json={"u": "https://video.test/2"}, request=request
            )

    async with httpx.AsyncClient(transport=SlowTransport()) as client:
        resolver = _resolver(client)
        results = await asyncio.wait_for(
            asyncio.gather(*(resolver.resolve("lien:12") for _ in range(10))),
            timeout=5,
        )

    assert results == ["https://video.test/2"] * 10
    assert len(api_requests) == 1
    assert resolver.cache == {("fresh-token", "12"): "https://video.test/2"}


@pytest.mark.asyncio
async def test_concurrent_resolves_of_different_liens_stay_parallel():
    arrived = []
    both_arrived = asyncio.Event()

    class BarrierTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            arrived.append(request.url.params["l"])
            if len(arrived) == 2:
                both_arrived.set()
            await asyncio.wait_for(both_arrived.wait(), timeout=2)
            return httpx.Response(
                200,
                json={"u": f"https://video.test/{request.url.params['l']}"},
                request=request,
            )

    async with httpx.AsyncClient(transport=BarrierTransport()) as client:
        resolver = _resolver(client)
        results = await asyncio.wait_for(
            asyncio.gather(resolver.resolve("lien:11"), resolver.resolve("lien:12")),
            timeout=5,
        )

    assert results == ["https://video.test/11", "https://video.test/12"]
    assert sorted(arrived) == ["11", "12"]


@pytest.mark.asyncio
async def test_concurrent_resolves_share_one_terminal_failure():
    api_requests = []

    class SlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            api_requests.append(request)
            await asyncio.sleep(0.05)
            if len(api_requests) == 1:
                return httpx.Response(200, json={"erreur": "absent"}, request=request)
            return httpx.Response(
                200, json={"u": "https://video.test/2"}, request=request
            )

    async with httpx.AsyncClient(transport=SlowTransport()) as client:
        resolver = _resolver(client)
        results = await asyncio.wait_for(
            asyncio.gather(
                *(resolver.resolve("lien:12") for _ in range(5)),
                return_exceptions=True,
            ),
            timeout=5,
        )
        assert len(api_requests) == 1
        assert all(isinstance(result, LinkError) for result in results)
        assert resolver.cache == {}
        # The shared failure is not sticky: a later resolve retries.
        assert await resolver.resolve("lien:12") == "https://video.test/2"
        assert len(api_requests) == 2


@pytest.mark.asyncio
async def test_failed_load_parse_leaves_page_url_data_and_cache_unchanged():
    def handler(request):
        if request.url.path == "/saison1/vostfr/":
            return httpx.Response(
                302, headers={"Location": "https://example.test/saison1/final/"}
            )
        return httpx.Response(200, text="<html>verification</html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = _resolver(client)
        old_data = resolver.data
        resolver.cache = {("fresh-token", "12"): "https://video.test/2"}
        with pytest.raises(LinkError):
            await resolver.load()

    assert resolver.page_url == PAGE_URL
    assert resolver.data is old_data
    assert resolver.cache == {("fresh-token", "12"): "https://video.test/2"}


@pytest.mark.asyncio
async def test_successful_load_commits_page_url_data_and_cache_clear():
    def handler(request):
        if request.url.path == "/saison1/vostfr/":
            return httpx.Response(
                302, headers={"Location": "https://example.test/saison1/final/"}
            )
        return httpx.Response(200, text=HTML.replace("fresh-token", "renewed"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = _resolver(client)
        resolver.cache = {("fresh-token", "12"): "https://video.test/2"}
        await resolver.load()

    assert resolver.page_url == "https://example.test/saison1/final/"
    assert resolver.data is not None
    assert resolver.data.token == "renewed"
    assert resolver.cache == {}


@pytest.mark.asyncio
async def test_cancelling_one_waiter_keeps_shared_resolution_alive():
    api_requests = []
    started = asyncio.Event()

    class SlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            api_requests.append(request)
            started.set()
            await asyncio.sleep(0.05)
            return httpx.Response(
                200, json={"u": "https://video.test/2"}, request=request
            )

    async with httpx.AsyncClient(transport=SlowTransport()) as client:
        resolver = _resolver(client)
        first = asyncio.create_task(resolver.resolve("lien:12"))
        second = asyncio.create_task(resolver.resolve("lien:12"))
        await asyncio.wait_for(started.wait(), timeout=5)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert await asyncio.wait_for(second, timeout=5) == "https://video.test/2"

    assert len(api_requests) == 1
