"""Rescan points 5 and 10: URL validation, bounded language fetches.

Point 5: ``Catalogue("")`` used to crash with a bare ``IndexError``
(``url[-1]``), and the same family lurked in ``Season`` (``split[-2]``
/ ``split[-3]`` on short URLs, host silently used as a name on
host-only URLs, wrong fallback name without a trailing slash).
Construction must validate the URL and raise a clear ``ValueError``.

Point 10: ``Season.get_all_pages`` fetched the nine language pages
sequentially. It must fetch them with bounded concurrency (like
``AnimeSama.search``: at most 5 in flight), keep tolerating 404s,
keep a persistent 429 fatal, and preserve the ``LangId`` order.
"""

import asyncio
from typing import get_args

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.langs import LangId
from anime_sama_api.link_resolver import RateLimitedError
from anime_sama_api.season import EpisodeDataUnavailableError, Season
from tests.helpers import make_sleep_recorder

LANG_IDS = list(get_args(LangId))


# --- Point 5: URL validation at construction -------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "one-piece",
        "/catalogue/one-piece/",
        "https://example.test",
        "https://example.test/",
        "ftp://example.test/catalogue/one-piece/",
        "https://example.test/catalogue/one-piece/?page=2",
        "https://example.test/catalogue/one-piece/#top",
        "https://exa mple.test/catalogue/one-piece/",
        "https://example.test:bad/catalogue/one-piece/",
        "https://example.test\\catalogue\\one-piece\\",
    ],
)
def test_catalogue_rejects_invalid_url_with_clear_error(url: str) -> None:
    with pytest.raises(ValueError, match="Invalid Catalogue URL"):
        Catalogue(url)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "saison1",
        "/catalogue/one-piece/saison1/",
        "https://example.test",
        "https://example.test/",
        "ftp://example.test/catalogue/one-piece/saison1/",
        "https://example.test/catalogue/one-piece/saison1/?page=2",
    ],
)
def test_season_rejects_invalid_url_with_clear_error(url: str) -> None:
    with pytest.raises(ValueError, match="Invalid Season URL"):
        Season(url)


@pytest.mark.asyncio
async def test_catalogue_without_trailing_slash_derives_name_from_last_segment():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    ) as client:
        catalogue = Catalogue("https://example.test/catalogue/one-piece", client=client)
    assert catalogue.url == "https://example.test/catalogue/one-piece/"
    assert catalogue.site_url == "https://example.test/"
    assert catalogue.name == "one-piece"


@pytest.mark.asyncio
async def test_season_without_trailing_slash_derives_names_from_segments():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    ) as client:
        season = Season(
            "https://example.test/catalogue/one-piece/saison1", client=client
        )
        single = Season("https://example.test/saison1/", client=client)
    assert season.url == "https://example.test/catalogue/one-piece/saison1/"
    assert season.site_url == "https://example.test/"
    assert season.name == "saison1"
    assert season.series_name == "one-piece"
    # No series segment: honest empty fallback, not the host name.
    assert single.name == "saison1"
    assert single.series_name == ""


# --- Point 10: bounded-concurrency language pages --------------------------


def make_html() -> str:
    return (
        '<script data-source="bdd">var eps1 = ["lien:101"];'
        'var epsJeton = "fixture-token";var epsOrdreFinal = true;</script>'
        "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


def lang_of(request: httpx.Request) -> str:
    return request.url.path.rstrip("/").rsplit("/", 1)[-1]


@pytest.mark.asyncio
async def test_language_pages_bounded_parallel_ordered_and_404_tolerated():
    missing = {"va", "vj"}
    in_flight = 0
    peak = 0
    fetched: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak
        lang_id = lang_of(request)
        fetched.append(lang_id)
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            # Later languages answer first: completion order is the
            # reverse of LangId order, results must not follow it.
            await asyncio.sleep(0.01 * (len(LANG_IDS) - LANG_IDS.index(lang_id)))
        finally:
            in_flight -= 1
        if lang_id in missing:
            return httpx.Response(404)
        return httpx.Response(200, text=make_html())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season("https://example.test/catalogue/test/saison1/", client=client)
        pages = await season.get_all_pages()

    # Bounded at 5 like search, yet still parallel (sequential peaks at 1).
    assert peak == 5
    assert sorted(fetched) == sorted(LANG_IDS)
    assert [page.lang_id for page in pages] == [
        lang_id for lang_id in LANG_IDS if lang_id not in missing
    ]


@pytest.mark.asyncio
async def test_language_pages_429_is_fatal_and_cancels_in_flight_fetches():
    _delays, fake_sleep = make_sleep_recorder()
    started: list[str] = []
    cancelled: list[str] = []
    batch_started = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        lang_id = lang_of(request)
        started.append(lang_id)
        if len(set(started)) == 5:
            batch_started.set()
        if lang_id == "va":
            # Answer 429 only once the whole bounded batch is in
            # flight (the timeout keeps a sequential regression
            # failing instead of hanging).
            try:
                await asyncio.wait_for(batch_started.wait(), timeout=2)
            except TimeoutError:
                pass
            return httpx.Response(429, headers={"Retry-After": "7"})
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(lang_id)
            raise
        return httpx.Response(200, text=make_html())  # pragma: no cover

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(
            "https://example.test/catalogue/test/saison1/",
            client=client,
            sleep=fake_sleep,
        )
        with pytest.raises(RateLimitedError, match="Retry-After: 7"):
            await season.get_all_pages()

    # The first bounded batch started; the 429 killed the call and the
    # sibling fetches were cancelled instead of running detached, and
    # languages beyond the bound never started.
    assert started[0] == "va"
    assert sorted(set(started)) == sorted(LANG_IDS[:5])
    assert sorted(cancelled) == sorted(LANG_IDS[1:5])


@pytest.mark.asyncio
async def test_language_pages_all_404_still_raises_unavailable():
    fetched: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        fetched.append(lang_of(request))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season("https://example.test/catalogue/test/saison1/", client=client)
        with pytest.raises(EpisodeDataUnavailableError):
            await season.get_all_pages()

    assert sorted(fetched) == sorted(LANG_IDS)


@pytest.mark.asyncio
async def test_language_pages_cancellation_cancels_and_drains_siblings():
    started: list[str] = []
    cleaned: list[str] = []
    batch_started = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        lang_id = lang_of(request)
        started.append(lang_id)
        if len(set(started)) == 5:
            batch_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Async cleanup: it only completes if the sibling fetch
            # is drained (and not cancelled a second time).
            await asyncio.sleep(0.05)
            cleaned.append(lang_id)
            raise
        return httpx.Response(200, text=make_html())  # pragma: no cover

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season("https://example.test/catalogue/test/saison1/", client=client)
        call = asyncio.create_task(season.get_all_pages())
        await asyncio.wait_for(batch_started.wait(), timeout=2)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call

    # The bounded batch started, languages beyond it never did, and
    # every in-flight fetch finished its cleanup before the
    # cancellation reached the caller: nothing runs detached.
    assert sorted(set(started)) == sorted(LANG_IDS[:5])
    assert sorted(cleaned) == sorted(LANG_IDS[:5])
