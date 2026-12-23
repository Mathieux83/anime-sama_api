"""Tour 5 vague 2 point 8: LinkResolver page-URL adoption hygiene.

A redirect target may carry userinfo (``user:password@host``) and a
query/fragment token. Adopting it verbatim as ``page_url`` leaked the
password and query token into the lien.php API request (userinfo in
the API URL, full URL in the Referer header). The adopted URL must be
validated and stripped of userinfo/query/fragment -- origin and path
stay, the API and its Referer need them -- and the API call must
sanitize its Referer/base the same way even for a resolver built
directly with a dirty page URL.
"""

from typing import cast

import httpx
import pytest

import anime_sama_api.link_resolver as link_resolver_module
from anime_sama_api.link_resolver import LinkError, LinkResolver, parse_page

PAGE_URL = "https://example.test/saison1/vostfr/"
HTML = (
    '<script data-source="bdd">var eps1 = ["lien:11", "lien:12"];'
    ' var epsJeton = "fresh-token"; var epsOrdreFinal = true;</script>'
)
SECRETS = ("page-secret", "query-secret", "fragment-secret")


async def _no_sleep(_delay: float) -> None:
    return None


@pytest.mark.asyncio
async def test_load_adopts_redirect_url_without_userinfo_query_fragment():
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/saison1/vostfr/":
            return httpx.Response(
                302,
                headers={
                    "Location": (
                        "https://user:page-secret@mirror.test:8443"
                        "/saison1/final/?token=query-secret#fragment-secret"
                    )
                },
            )
        if request.url.path == "/saison1/final/":
            return httpx.Response(200, text=HTML)
        return httpx.Response(200, json={"u": "https://video.test/2"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = LinkResolver(client, PAGE_URL, sleep=_no_sleep)
        await resolver.load()
        assert await resolver.resolve("lien:12") == "https://video.test/2"

    assert resolver.page_url == "https://mirror.test:8443/saison1/final/"
    api_request = requests[-1]
    assert str(api_request.url).startswith("https://mirror.test:8443/api/lien.php?")
    assert api_request.url.username == ""
    assert api_request.url.password == ""
    assert api_request.headers["referer"] == "https://mirror.test:8443/saison1/final/"
    for secret in SECRETS:
        assert secret not in resolver.page_url
        assert secret not in str(api_request.url)
        assert secret not in api_request.headers["referer"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dirty_page_url", "clean_page_url"),
    [
        (
            (
                "https://user:page-secret@example.test:8443/saison1/vostfr/"
                "?token=query-secret#fragment-secret"
            ),
            "https://example.test:8443/saison1/vostfr/",
        ),
        (
            (
                "https://user:page-secret@[2001:db8::1]:8443/saison1/vostfr/"
                "?token=query-secret#fragment-secret"
            ),
            "https://[2001:db8::1]:8443/saison1/vostfr/",
        ),
    ],
)
async def test_api_referer_and_base_sanitized_for_dirty_page_url(
    dirty_page_url, clean_page_url
):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"u": "https://video.test/2"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = LinkResolver(client, dirty_page_url, sleep=_no_sleep)
        resolver.data = parse_page(HTML)
        assert await resolver.resolve("lien:12") == "https://video.test/2"

    assert len(requests) == 1
    api_request = requests[0]
    origin = clean_page_url.split("/saison1/")[0]
    assert str(api_request.url).startswith(f"{origin}/api/lien.php?")
    assert api_request.url.username == ""
    assert api_request.url.password == ""
    assert api_request.headers["referer"] == clean_page_url
    for secret in SECRETS:
        assert secret not in str(api_request.url)
        assert secret not in api_request.headers["referer"]


@pytest.mark.asyncio
async def test_invalid_adopted_url_leaves_page_url_data_and_cache_unchanged(
    monkeypatch,
):
    class FakeResponse:
        status_code = 200
        text = HTML
        url = (
            "ftp://user:page-secret@example.test/saison1/final/"
            "?token=query-secret#fragment-secret"
        )

    async def fake_get(client: object, url: str, *, sleep: object) -> httpx.Response:
        return cast(httpx.Response, FakeResponse())

    monkeypatch.setattr(link_resolver_module, "get_without_downgrade", fake_get)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200))
    ) as client:
        resolver = LinkResolver(client, PAGE_URL, sleep=_no_sleep)
        resolver.data = parse_page(HTML)
        old_data = resolver.data
        resolver.cache = {("fresh-token", "12"): "https://video.test/2"}
        with pytest.raises(LinkError) as excinfo:
            await resolver.load()

    for secret in SECRETS:
        assert secret not in str(excinfo.value)
    assert resolver.page_url == PAGE_URL
    assert resolver.data is old_data
    assert resolver.cache == {("fresh-token", "12"): "https://video.test/2"}


@pytest.mark.asyncio
async def test_api_refuses_invalid_page_url_without_any_request():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"u": "https://video.test/2"})

    dirty_page_url = (
        "ftp://user:page-secret@example.test/saison1/vostfr/"
        "?token=query-secret#fragment-secret"
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = LinkResolver(client, dirty_page_url, sleep=_no_sleep)
        resolver.data = parse_page(HTML)
        with pytest.raises(LinkError) as excinfo:
            await resolver.resolve("lien:12")

    assert requests == []
    for secret in SECRETS:
        assert secret not in str(excinfo.value)
