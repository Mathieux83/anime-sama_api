"""Tour 3 vague 1 point 4: find_site_url refuses https->http downgrades.

A same-host downgrade (HTTP redirect or provider/transfer link) would
send the next request -- cookies/token included -- in cleartext and
poison the on-disk cache with an http origin. It is refused before any
http request is issued, on the provider chain and on cached-URL
revalidation alike. A cross-host http target stays allowed: only a
host already reached over https is a downgrade.
"""

import json

import httpx
import pytest

from anime_sama_api.top_level import find_site_url
from tests.helpers import make_sleep_recorder

HOMEPAGE = (
    "<html><head><title>Anime-Sama</title></head>"
    '<body><a href="/catalogue/">Catalogue</a></body></html>'
)


def _write_cache(path, url):
    path.write_text(
        json.dumps({"url": url, "resolved_at": "2026-12-19T12:00:00+00:00"}),
        encoding="utf-8",
    )


async def _find(handler, cache_path):
    _delays, fake_sleep = make_sleep_recorder()
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        return await find_site_url(client, cache_path=cache_path, sleep=fake_sleep)


def _assert_no_cleartext(requests):
    cleartext = [str(r.url) for r in requests if r.url.scheme == "http"]
    assert cleartext == []


@pytest.mark.asyncio
async def test_provider_redirect_downgrade_same_host_refused(tmp_path):
    cache_path = tmp_path / "last_site_url.json"
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.scheme == "https":
            return httpx.Response(
                302, headers={"Location": "http://anime-sama.pw:8080/"}
            )
        return httpx.Response(200, text=HOMEPAGE)

    url = await _find(handler, cache_path)

    assert url is None
    _assert_no_cleartext(requests)
    assert not cache_path.exists()


@pytest.mark.asyncio
async def test_provider_link_downgrade_same_host_refused(tmp_path):
    cache_path = tmp_path / "last_site_url.json"
    requests = []
    page = '<a href="http://anime-sama.pw/">Acceder a Anime-Sama</a>'

    def handler(request):
        requests.append(request)
        if request.url.scheme == "https":
            return httpx.Response(200, text=page)
        return httpx.Response(200, text=HOMEPAGE)

    url = await _find(handler, cache_path)

    assert url is None
    _assert_no_cleartext(requests)
    assert not cache_path.exists()


@pytest.mark.asyncio
async def test_intermediate_hop_downgrade_same_host_refused(tmp_path):
    cache_path = tmp_path / "last_site_url.json"
    requests = []
    page = '<a href="https://anime-sama.to/">Acceder a Anime-Sama</a>'

    def handler(request):
        requests.append(request)
        if request.url.host == "anime-sama.pw":
            return httpx.Response(200, text=page)
        if request.url.scheme == "https":
            return httpx.Response(
                302, headers={"Location": "http://anime-sama.to/transfert/"}
            )
        return httpx.Response(200, text=HOMEPAGE)

    url = await _find(handler, cache_path)

    assert url is None
    _assert_no_cleartext(requests)
    assert not cache_path.exists()


@pytest.mark.asyncio
async def test_laundered_downgrade_back_to_https_host_refused(tmp_path):
    # https pw -> https to -> http pw: no single step downgrades the
    # host it leaves, but pw was already reached over https.
    cache_path = tmp_path / "last_site_url.json"
    requests = []
    page = '<a href="https://anime-sama.to/">Acceder a Anime-Sama</a>'

    def handler(request):
        requests.append(request)
        if request.url.host == "anime-sama.pw" and request.url.scheme == "https":
            return httpx.Response(200, text=page)
        if request.url.host == "anime-sama.to":
            return httpx.Response(302, headers={"Location": "http://anime-sama.pw/"})
        return httpx.Response(200, text=HOMEPAGE)

    url = await _find(handler, cache_path)

    assert url is None
    _assert_no_cleartext(requests)
    assert not cache_path.exists()


@pytest.mark.asyncio
async def test_cached_url_redirect_downgrade_same_host_refused(tmp_path):
    cache_path = tmp_path / "last_site_url.json"
    _write_cache(cache_path, "https://anime-sama.tv/")
    cache_before = cache_path.read_text(encoding="utf-8")
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.host == "anime-sama.pw":
            return httpx.Response(500, text="provider down")
        if request.url.scheme == "https":
            return httpx.Response(302, headers={"Location": "http://anime-sama.tv/"})
        return httpx.Response(200, text=HOMEPAGE)

    url = await _find(handler, cache_path)

    assert url is None
    _assert_no_cleartext(requests)
    # The cache is neither poisoned with the http origin nor rewritten.
    assert cache_path.read_text(encoding="utf-8") == cache_before


@pytest.mark.asyncio
async def test_cross_host_http_target_still_allowed(tmp_path):
    cache_path = tmp_path / "last_site_url.json"
    page = '<a href="http://anime-sama.tv/">Acceder a Anime-Sama</a>'

    def handler(request):
        if request.url.host == "anime-sama.pw":
            return httpx.Response(200, text=page)
        return httpx.Response(200, text=HOMEPAGE)

    url = await _find(handler, cache_path)

    assert url == "http://anime-sama.tv/"
    assert json.loads(cache_path.read_text(encoding="utf-8"))["url"] == url


@pytest.mark.asyncio
async def test_relative_https_redirect_still_followed(tmp_path):
    cache_path = tmp_path / "last_site_url.json"

    def handler(request):
        if request.url.path == "/":
            return httpx.Response(302, headers={"Location": "/accueil/"})
        return httpx.Response(200, text=HOMEPAGE)

    url = await _find(handler, cache_path)

    assert url == "https://anime-sama.pw/"


@pytest.mark.asyncio
async def test_https_redirect_loop_returns_none(tmp_path):
    cache_path = tmp_path / "last_site_url.json"
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/":
            return httpx.Response(
                302, headers={"Location": "https://anime-sama.pw/boucle/"}
            )
        return httpx.Response(302, headers={"Location": "https://anime-sama.pw/"})

    url = await _find(handler, cache_path)

    assert url is None
    assert len(requests) == 2
    assert not cache_path.exists()


@pytest.mark.asyncio
async def test_trailing_dot_downgrade_same_host_refused(tmp_path):
    cache_path = tmp_path / "last_site_url.json"
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.scheme == "https":
            return httpx.Response(302, headers={"Location": "http://anime-sama.pw./"})
        return httpx.Response(200, text=HOMEPAGE)

    url = await _find(handler, cache_path)

    assert url is None
    _assert_no_cleartext(requests)
    assert not cache_path.exists()
