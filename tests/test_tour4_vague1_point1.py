"""Tour 4 vague 1 point 1: LinkResolver.load() refuses downgrades.

load() let httpx follow redirects, so an https->http redirect to the
same host was followed and adopted as page_url; the lien.php token
then went out in cleartext. It now follows hops manually through
get_without_downgrade and refuses before any cleartext request --
including a downgrade laundered through another host. A cross-host
http target is a new origin: followed, final URL adopted. The
recording transport proves which URLs were actually requested.
"""

import httpx
import pytest

from anime_sama_api.link_resolver import LinkResolver
from anime_sama_api.site_http import SiteRequestError
from tests.helpers import make_sleep_recorder

pytest_plugins = ("pytest_asyncio",)

PAGE_URL = "https://example.test/catalogue/alpha/saison1/vostfr/"
PAGE_HTML = (
    '<script data-source="bdd">var eps1 = ["lien:101"];'
    'var epsJeton = "fixture-token"; var epsOrdreFinal = true;</script>'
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
async def test_load_downgrade_refused_before_cleartext_request():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.scheme == "https":
            return httpx.Response(
                302,
                headers={
                    "Location": "http://example.test/catalogue/alpha/saison1/vostfr/"
                },
            )
        return httpx.Response(200, text=PAGE_HTML)

    client, requested = recording_client(handler)
    async with client:
        resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="downgrade"):
            await resolver.load()

    # Refused before the cleartext hop: page_url not adopted, no page
    # data (so no lien.php token can be sent over http either).
    assert resolver.page_url == PAGE_URL
    assert resolver.data is None
    assert requested == [PAGE_URL]
    assert_no_cleartext(requested)


@pytest.mark.asyncio
async def test_load_laundered_downgrade_refused_before_cleartext():
    # https example -> https other -> http example: no single hop
    # downgrades its own host, but example was already reached over
    # https in this chain, so the http hop is refused up front.
    _delays, fake_sleep = make_sleep_recorder()
    locations = {
        "example.test": "https://other.example.test/catalogue/alpha/saison1/vostfr/",
        "other.example.test": "http://example.test/catalogue/alpha/saison1/vostfr/",
    }

    def handler(request):
        location = locations.get(request.url.host)
        if request.url.scheme == "https" and location is not None:
            return httpx.Response(302, headers={"Location": location})
        return httpx.Response(200, text=PAGE_HTML)

    client, requested = recording_client(handler)
    async with client:
        resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="downgrade"):
            await resolver.load()

    assert resolver.page_url == PAGE_URL
    assert resolver.data is None
    assert requested == [
        PAGE_URL,
        "https://other.example.test/catalogue/alpha/saison1/vostfr/",
    ]
    assert_no_cleartext(requested)


@pytest.mark.asyncio
async def test_load_cross_host_http_redirect_is_followed_and_adopted():
    # A cross-host http target is a new origin, not a downgrade of a
    # known https host: followed and its final URL adopted, like the
    # catalogue/season fetches.
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        if request.url.host == "example.test":
            return httpx.Response(
                302,
                headers={
                    "Location": "http://new.example.test/catalogue/alpha/saison1/vostfr/"
                },
            )
        return httpx.Response(200, text=PAGE_HTML)

    client, requested = recording_client(handler)
    async with client:
        resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
        text = await resolver.load()

    assert text == PAGE_HTML
    assert resolver.page_url == (
        "http://new.example.test/catalogue/alpha/saison1/vostfr/"
    )
    assert resolver.data is not None
    assert resolver.data.token == "fixture-token"
    assert requested == [
        PAGE_URL,
        "http://new.example.test/catalogue/alpha/saison1/vostfr/",
    ]
