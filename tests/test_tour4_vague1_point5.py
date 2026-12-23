"""Tour 4 vague 1 point 5: season URL adoption must not contaminate
the language batch.

``Season._fetch_language_page`` used to mutate ``self.url`` as soon as
one language page redirected, while the other language fetches were
still queued behind the concurrency semaphore: a single language
redirected to another series (``other/saison9``) made every later
language fetch that other series, depending on completion timing,
and the episodes of two series were merged. The batch now starts
from a frozen base URL, adoption candidates are collected, and the
season URL only moves after the batch, deterministically: a pure
origin change (identical parent path) is adopted, a path change is
adopted only when at least two languages agree on the same
candidate, and conflicting candidates adopt nothing.
"""

import asyncio
import json

import httpx
import pytest

from anime_sama_api.season import Season

SEASON_URL = "https://example.test/catalogue/alpha/saison1/"
OTHER_URL = "https://example.test/catalogue/other/saison9/"
THIRD_URL = "https://example.test/catalogue/third/saison2/"
NEW_SEASON_URL = "https://new.example.test/catalogue/alpha/saison1/"
LANG_IDS = ["va", "vcn", "vf", "vf1", "vf2", "vj", "vkr", "vqc", "vostfr"]


def make_html(ref: str) -> str:
    declarations = [
        f"var eps1 = {json.dumps([ref])};",
        'var epsJeton = "fixture-token";',
        "var epsOrdreFinal = true;",
    ]
    return (
        '<script data-source="bdd">'
        + "".join(declarations)
        + "</script>"
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


def redirect(location: str) -> httpx.Response:
    return httpx.Response(302, headers={"Location": location})


class GatedTransport(httpx.AsyncBaseTransport):
    """Hold every original page except ``va`` until the ``va``
    redirect target has been requested, so the redirected language
    provably completes before the queued languages build their URLs
    (the timing that used to contaminate them)."""

    def __init__(self, handler):
        self.handler = handler
        self.requests: list[str] = []
        self.redirected = asyncio.Event()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        if url == OTHER_URL + "va/":
            self.redirected.set()
        elif url.startswith(SEASON_URL) and url != SEASON_URL + "va/":
            await self.redirected.wait()
        response = self.handler(request)
        response.request = request
        return response


@pytest.mark.asyncio
async def test_single_language_redirect_contaminates_no_other_language():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SEASON_URL + "va/":
            return redirect(OTHER_URL + "va/")
        if url == OTHER_URL + "va/":
            return httpx.Response(200, text=make_html("lien:901"))
        if url == SEASON_URL + "vf/":
            return httpx.Response(200, text=make_html("lien:301"))
        if url == SEASON_URL + "vostfr/":
            return httpx.Response(200, text=make_html("lien:101"))
        if url.startswith(OTHER_URL):
            # Contamination bait: another series answering every
            # language it is wrongly asked for.
            return httpx.Response(200, text=make_html("lien:999"))
        return httpx.Response(404)

    transport = GatedTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        season = Season(SEASON_URL, client=client)
        episodes = await season.episodes()

    # Only the redirected language itself ever requests the other
    # series; every other language is asked on the frozen base.
    assert [u for u in transport.requests if u.startswith(OTHER_URL)] == [
        OTHER_URL + "va/"
    ]
    assert {u for u in transport.requests if u.startswith(SEASON_URL)} == {
        SEASON_URL + lang_id + "/" for lang_id in LANG_IDS
    }
    # A lone path change is not adopted as the season URL.
    assert season.url == SEASON_URL
    assert season.site_url == "https://example.test/"
    assert set(episodes[0].languages) == {"va", "vf", "vostfr"}
    assert list(episodes[0].languages["vf"]) == ["lien:301"]
    assert list(episodes[0].languages["vostfr"]) == ["lien:101"]


@pytest.mark.asyncio
async def test_legitimate_origin_change_is_still_adopted():
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requests.append(url)
        if url == SEASON_URL + "vostfr/":
            return redirect(NEW_SEASON_URL + "vostfr/")
        if url == NEW_SEASON_URL + "vostfr/":
            return httpx.Response(200, text=make_html("lien:101"))
        if url == SEASON_URL + "vf/":
            return httpx.Response(200, text=make_html("lien:301"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        episodes = await season.episodes()

    # The batch itself never leaves the frozen base, even though the
    # origin move is adopted once the batch is done.
    assert [u for u in requests if u.startswith(NEW_SEASON_URL)] == [
        NEW_SEASON_URL + "vostfr/"
    ]
    assert season.url == NEW_SEASON_URL
    assert season.site_url == "https://new.example.test/"
    assert set(episodes[0].languages) == {"vf", "vostfr"}


@pytest.mark.asyncio
async def test_concordant_candidates_adopt_a_path_change():
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requests.append(url)
        if url in (SEASON_URL + "vf/", SEASON_URL + "vostfr/"):
            lang_id = url.removeprefix(SEASON_URL)
            return redirect(OTHER_URL + lang_id)
        if url in (OTHER_URL + "vf/", OTHER_URL + "vostfr/"):
            return httpx.Response(200, text=make_html("lien:901"))
        if url.startswith(OTHER_URL):
            return httpx.Response(200, text=make_html("lien:999"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        episodes = await season.episodes()

    assert {u for u in requests if u.startswith(OTHER_URL)} == {
        OTHER_URL + "vf/",
        OTHER_URL + "vostfr/",
    }
    # Two languages agreeing on the same new parent path is a real
    # move, adopted after the batch.
    assert season.url == OTHER_URL
    assert set(episodes[0].languages) == {"vf", "vostfr"}


@pytest.mark.asyncio
async def test_conflicting_candidates_adopt_nothing():
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requests.append(url)
        if url == SEASON_URL + "va/":
            return httpx.Response(200, text=make_html("lien:201"))
        if url == SEASON_URL + "vf/":
            return redirect(OTHER_URL + "vf/")
        if url == SEASON_URL + "vostfr/":
            return redirect(THIRD_URL + "vostfr/")
        if url in (OTHER_URL + "vf/", THIRD_URL + "vostfr/"):
            return httpx.Response(200, text=make_html("lien:901"))
        if url.startswith((OTHER_URL, THIRD_URL)):
            return httpx.Response(200, text=make_html("lien:999"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        await season.episodes()

    assert [u for u in requests if u.startswith(OTHER_URL)] == [OTHER_URL + "vf/"]
    assert [u for u in requests if u.startswith(THIRD_URL)] == [THIRD_URL + "vostfr/"]
    assert season.url == SEASON_URL
    assert season.site_url == "https://example.test/"


@pytest.mark.asyncio
async def test_origin_and_path_change_from_one_language_is_not_adopted():
    moved = "https://new.example.test/catalogue/other/saison9/"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SEASON_URL + "vostfr/":
            return redirect(moved + "vostfr/")
        if url == moved + "vostfr/":
            return httpx.Response(200, text=make_html("lien:901"))
        if url == SEASON_URL + "vf/":
            return httpx.Response(200, text=make_html("lien:301"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        await season.episodes()

    # Only a pure origin change (identical parent path) is adopted
    # from a single language; origin + path needs concordance.
    assert season.url == SEASON_URL
    assert season.site_url == "https://example.test/"
