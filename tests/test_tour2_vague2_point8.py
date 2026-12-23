"""Tour 2 vague 2 point 8: bounds on response body, lien ID, API error."""

import httpx
import pytest

from anime_sama_api import site_http
from anime_sama_api.link_resolver import (
    LinkError,
    LinkResolver,
    RateLimitedError,
    parse_page,
)
from anime_sama_api.site_http import SiteRequestError, get_with_retries
from tests.helpers import make_sleep_recorder

pytest_plugins = ("pytest_asyncio",)

HTML = (
    '<script data-source="bdd">var eps1=["lien:11"]; '
    'var epsJeton="token"; var epsOrdreFinal=true;</script>'
)


class RecordingStream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.pulled = 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.pulled += 1
            yield chunk


def make_resolver(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def no_sleep(delay):
        return None

    resolver = LinkResolver(
        client, "https://example.test/saison1/vostfr/", sleep=no_sleep
    )
    resolver.data = parse_page(HTML)
    return resolver


@pytest.mark.asyncio
async def test_oversized_body_is_refused_without_retry(monkeypatch):
    monkeypatch.setattr(site_http, "_MAX_RESPONSE_BODY_BYTES", 8, raising=False)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=b"123456789")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError, match="larger than 8 bytes"):
            await get_with_retries(client, "https://example.test/page")

    assert len(requests) == 1


@pytest.mark.asyncio
async def test_body_at_cap_is_accepted(monkeypatch):
    monkeypatch.setattr(site_http, "_MAX_RESPONSE_BODY_BYTES", 8, raising=False)
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=b"12345678")
    )
    async with httpx.AsyncClient(transport=transport) as client:
        response = await get_with_retries(client, "https://example.test/page")

    assert response.text == "12345678"


@pytest.mark.asyncio
async def test_oversized_stream_stops_before_consuming_everything(monkeypatch):
    monkeypatch.setattr(site_http, "_MAX_RESPONSE_BODY_BYTES", 8, raising=False)
    stream = RecordingStream([b"x" * 70_000, b"y" * 70_000, b"z" * 70_000])
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=stream))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(SiteRequestError, match="larger than 8 bytes"):
            await get_with_retries(client, "https://example.test/page")

    assert stream.pulled == 1


@pytest.mark.asyncio
async def test_oversized_retryable_body_is_not_read(monkeypatch):
    monkeypatch.setattr(site_http, "_MAX_RESPONSE_BODY_BYTES", 8, raising=False)
    stream = RecordingStream([b"x" * 70_000])
    delays, fake_sleep = make_sleep_recorder()
    responses = iter(
        [httpx.Response(500, stream=stream), httpx.Response(200, text="ok")]
    )
    transport = httpx.MockTransport(lambda request: next(responses))
    async with httpx.AsyncClient(transport=transport) as client:
        response = await get_with_retries(
            client, "https://example.test/page", sleep=fake_sleep
        )

    assert response.text == "ok"
    assert stream.pulled == 0
    assert delays == [0.5]


@pytest.mark.asyncio
@pytest.mark.parametrize("reference", ["lien:" + "1" * 21, "lien:١٢٣"])
async def test_lien_identifier_is_bounded_ascii_digits(reference):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"u": "https://video.test/1"})

    resolver = make_resolver(handler)
    with pytest.raises(LinkError, match="Invalid lien ID"):
        await resolver.resolve(reference)
    await resolver.client.aclose()

    assert calls == []


@pytest.mark.asyncio
async def test_lien_identifier_at_cap_is_accepted():
    resolver = make_resolver(
        lambda request: httpx.Response(200, json={"u": "https://video.test/1"})
    )
    assert await resolver.resolve("lien:" + "1" * 20) == "https://video.test/1"
    await resolver.client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["x" * 5000, {"detail": "y" * 5000}])
async def test_api_error_field_is_truncated(error):
    resolver = make_resolver(
        lambda request: httpx.Response(200, json={"erreur": error})
    )
    with pytest.raises(LinkError) as caught:
        await resolver.resolve("lien:11")
    await resolver.client.aclose()

    message = str(caught.value)
    assert message.startswith("API error: ")
    assert "truncated" in message
    assert len(message) <= 260


@pytest.mark.asyncio
async def test_retry_after_header_is_truncated():
    resolver = make_resolver(
        lambda request: httpx.Response(429, headers={"Retry-After": "9" * 5000})
    )
    with pytest.raises(RateLimitedError) as caught:
        await resolver.resolve("lien:11")
    await resolver.client.aclose()

    message = str(caught.value)
    assert "truncated" in message
    assert len(message) <= 300
