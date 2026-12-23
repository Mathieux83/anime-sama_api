import ast
import asyncio
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from typing import cast

import httpx
import pytest

from anime_sama_api.link_resolver import (
    LinkError,
    LinkResolver,
    RateLimitedError,
    parse_page,
)
from anime_sama_api.site_http import SiteRequestError
from tests.helpers import make_sleep_recorder

pytest_plugins = ("pytest_asyncio",)

HTML = """<script>var eps1 = ["wrong"];</script>
<script data-source="bdd">var eps1 = ["lien:11", "lien:12", ""];
var eps2 = ["lien:21", "lien:22"];
var eps10 = ["lien:101", "lien:102"];
var epsJeton = "fresh-token"; var epsOrdreFinal = true;</script>
<script>function noms(){resetListe();
finirListe(1);
}</script>"""


class Response:
    def __init__(
        self,
        payload=None,
        status=200,
        text=HTML,
        url="https://example.test/saison1/vostfr/",
        headers=None,
    ):
        self.payload, self.status_code, self.text = payload, status, text
        self.url, self.headers = url, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("HTTP " + str(self.status_code))

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class Client:
    def __init__(self, responses):
        self.responses, self.calls = iter(responses), []

    def stream(self, method, url, **kwargs):
        self.calls.append((url, kwargs))
        fake = next(self.responses)
        request = httpx.Request(method, fake.url)
        if isinstance(fake.payload, Exception):
            response = httpx.Response(
                fake.status_code, text="not json", headers=fake.headers, request=request
            )
        elif fake.payload is not None:
            response = httpx.Response(
                fake.status_code,
                json=fake.payload,
                headers=fake.headers,
                request=request,
            )
        else:
            response = httpx.Response(
                fake.status_code, text=fake.text, headers=fake.headers, request=request
            )

        @asynccontextmanager
        async def context():
            yield response

        return context()


class Tests(unittest.IsolatedAsyncioTestCase):
    def resolver(self, responses):
        client = Client(responses)
        resolver = LinkResolver(
            cast(httpx.AsyncClient, client), "https://example.test/saison1/vostfr/"
        )
        resolver.data = parse_page(HTML)
        return resolver, client

    def test_parse(self):
        data = parse_page(HTML)
        self.assertEqual(data.players[1], ["lien:11", "lien:12", ""])
        self.assertEqual(data.token, "fresh-token")
        self.assertTrue(data.final_order)
        self.assertEqual(sorted(data.players), [1, 2, 10])

    def test_missing_token(self):
        with self.assertRaises(LinkError):
            parse_page(HTML.replace('var epsJeton = "fresh-token";', ""))

    def test_missing_bdd(self):
        with self.assertRaises(LinkError):
            parse_page("<script>var eps1=[];</script>")

    async def test_absent(self):
        resolver, client = self.resolver([Response({"erreur": "absent"})])
        with self.assertRaises(LinkError):
            await resolver.resolve("lien:12")
        self.assertEqual(len(client.calls), 1)

    async def test_bad_url(self):
        resolver, _ = self.resolver([Response({"u": "javascript:bad"})])
        with self.assertRaises(LinkError):
            await resolver.resolve("lien:12")

    async def test_expired(self):
        new_html = HTML.replace("fresh-token", "renewed-token")
        resolver, client = self.resolver(
            [
                Response({"erreur": "expire"}),
                Response(text=new_html),
                Response({"u": "https://video.test/2"}),
            ]
        )
        self.assertEqual(await resolver.resolve("lien:12"), "https://video.test/2")
        self.assertEqual(client.calls[-1][1]["params"]["j"], "renewed-token")

    async def test_resolve_cache(self):
        resolver, client = self.resolver([Response({"u": "https://video.test/2"})])
        await resolver.resolve("lien:12")
        await resolver.resolve("lien:12")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0][1]["params"], {"j": "fresh-token", "l": "12"})

    async def test_429_no_retry(self):
        resolver, client = self.resolver(
            [Response(status=429, headers={"Retry-After": "60"})]
        )
        with self.assertRaisesRegex(RateLimitedError, "60"):
            await resolver.resolve("lien:12")
        self.assertEqual(len(client.calls), 1)

    async def test_non_json(self):
        resolver, _ = self.resolver([Response(ValueError("HTML"))])
        with self.assertRaises(LinkError):
            await resolver.resolve("lien:12")

    async def test_direct_url_no_api(self):
        resolver, client = self.resolver([])
        self.assertEqual(
            await resolver.resolve("https://video.test/x"), "https://video.test/x"
        )
        self.assertEqual(client.calls, [])

    def test_listing_contains_no_resolve_call(self):
        tree = ast.parse(
            (
                Path(__file__).resolve().parents[1] / "anime_sama_api" / "season.py"
            ).read_text(encoding="utf-8")
        )
        method = next(
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.AsyncFunctionDef) and n.name == "get_all_pages"
        )
        self.assertFalse(
            any(
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == "resolve"
                for n in ast.walk(method)
            )
        )


if __name__ == "__main__":
    unittest.main()


# --- Seam integration: counting tests over MockTransport ---

PAGE_URL = "https://example.test/saison1/vostfr/"


def make_resolver(client, fake_sleep):
    resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
    resolver.data = parse_page(HTML)
    return resolver


@pytest.mark.asyncio
async def test_load_recovers_after_transient_500():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(500, text="server error")
        return httpx.Response(200, text=HTML)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
        text = await resolver.load()

    assert text == HTML
    data = resolver.data
    assert data is not None
    assert data.token == "fresh-token"
    assert len(requests) == 2
    assert delays == [0.5]


@pytest.mark.asyncio
async def test_load_raises_site_request_error_on_404():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(404, text="not found")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="404"):
            await resolver.load()

    assert len(requests) == 1


@pytest.mark.asyncio
async def test_load_raises_site_request_error_after_persistent_500():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(500, text="server error")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
        with pytest.raises(SiteRequestError, match="500"):
            await resolver.load()

    assert len(requests) == 3


@pytest.mark.asyncio
async def test_load_follows_redirect_and_updates_page_url():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/saison1/vostfr/":
            return httpx.Response(
                302, headers={"Location": "https://example.test/saison1/final/"}
            )
        return httpx.Response(200, text=HTML)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
        await resolver.load()

    assert resolver.page_url == "https://example.test/saison1/final/"
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_resolve_api_call_preserves_referer_and_seam_timeout():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"u": "https://video.test/2"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = make_resolver(client, fake_sleep)
        assert await resolver.resolve("lien:12") == "https://video.test/2"

    assert len(requests) == 1
    assert requests[0].headers["referer"] == PAGE_URL
    assert requests[0].extensions["timeout"] == {
        "connect": 10.0,
        "read": 10.0,
        "write": 10.0,
        "pool": 10.0,
    }


@pytest.mark.asyncio
async def test_resolve_429_is_immediate_single_attempt():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(429, headers={"Retry-After": "60"}, text="slow down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = make_resolver(client, fake_sleep)
        with pytest.raises(RateLimitedError, match="60"):
            await resolver.resolve("lien:12")

    # attempts=1 through the seam: no seam retry, no resolver retry.
    assert len(requests) == 1
    assert delays == []


@pytest.mark.asyncio
async def test_resolve_recovers_after_api_500_via_resolver_retry():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(500, text="server error")
        return httpx.Response(200, json={"u": "https://video.test/2"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = make_resolver(client, fake_sleep)
        assert await resolver.resolve("lien:12") == "https://video.test/2"

    assert len(requests) == 2
    assert delays == [1]


@pytest.mark.asyncio
async def test_resolve_definitive_404_is_single_attempt_without_token_in_error():
    delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(404, text="not found")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = make_resolver(client, fake_sleep)
        with pytest.raises(SiteRequestError, match="404") as excinfo:
            await resolver.resolve("lien:12")

    # The epsJeton travels as ?j=...: it must never reach the message.
    assert "fresh-token" not in str(excinfo.value)
    assert "j=" not in str(excinfo.value)
    assert "/api/lien.php" in str(excinfo.value)
    # A definitive failure cannot heal: no resolver retry, no sleep.
    assert len(requests) == 1
    assert delays == []


@pytest.mark.asyncio
async def test_resolve_refreshes_token_on_expire():
    _delays, fake_sleep = make_sleep_recorder()
    api_requests = []
    page_requests = []

    def handler(request):
        if request.url.path == "/api/lien.php":
            api_requests.append(request)
            if len(api_requests) == 1:
                return httpx.Response(200, json={"erreur": "expire"})
            return httpx.Response(200, json={"u": "https://video.test/2"})
        page_requests.append(request)
        return httpx.Response(200, text=HTML.replace("fresh-token", "renewed-token"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = make_resolver(client, fake_sleep)
        assert await resolver.resolve("lien:12") == "https://video.test/2"

    assert len(api_requests) == 2
    assert len(page_requests) == 1
    assert api_requests[-1].url.params["j"] == "renewed-token"


@pytest.mark.asyncio
async def test_resolve_cache_avoids_second_api_call():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"u": "https://video.test/2"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = make_resolver(client, fake_sleep)
        await resolver.resolve("lien:12")
        await resolver.resolve("lien:12")

    assert len(requests) == 1


def test_parse_page_token_is_empty_string_for_direct_urls_without_token():
    html = '<script data-source="bdd">var eps1 = ["https://video.test/1"];</script>'
    data = parse_page(html)
    assert data.token == ""


@pytest.mark.asyncio
async def test_data_is_none_before_load_and_set_after():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        return httpx.Response(200, text=HTML)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
        # Reading data before load() returns None; it never raises
        # and never triggers a fetch.
        assert resolver.data is None
        await resolver.load()
        data = resolver.data
        assert data is not None
        assert data.token == "fresh-token"
        resolver.data = None
        assert resolver.data is None


@pytest.mark.asyncio
async def test_concurrent_resolve_loads_page_once():
    _delays, fake_sleep = make_sleep_recorder()
    page_requests = []
    api_requests = []

    class SlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if request.url.path == "/api/lien.php":
                api_requests.append(request)
                return httpx.Response(
                    200, json={"u": "https://video.test/2"}, request=request
                )
            page_requests.append(request)
            # Real suspension point: both resolutions are in flight
            # before the page lands, so an unlocked _ensure_data
            # would issue a second page request, and that second
            # load() would clear the cache the first one filled.
            await asyncio.sleep(0.05)
            return httpx.Response(200, text=HTML, request=request)

    async with httpx.AsyncClient(transport=SlowTransport()) as client:
        resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
        # wait_for doubles as the deadlock guard: sharing the
        # refresh lock must never wedge concurrent first uses.
        results = await asyncio.wait_for(
            asyncio.gather(resolver.resolve("lien:12"), resolver.resolve("lien:12")),
            timeout=5,
        )
        assert results == ["https://video.test/2"] * 2
        assert len(page_requests) == 1
        assert resolver.cache == {("fresh-token", "12"): "https://video.test/2"}
        # Cache intact and usable: a third resolution hits no network.
        before = (len(page_requests), len(api_requests))
        assert await resolver.resolve("lien:12") == "https://video.test/2"
        assert (len(page_requests), len(api_requests)) == before
