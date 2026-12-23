"""Search and catalogue: pagination, bounded concurrency, metadata.

Covers search pagination derived from the pagination block and capped,
bounded-concurrency fetching of later search pages (streaming, ordered,
cancellation-safe), refusal of an empty CLI anime name, Catalogue/Season
URL validation, bounded parallel language-page fetching, and catalogue
metadata display/parsing (fancy name, news entities, maturity alert).
"""

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from io import StringIO
from typing import cast, get_args

import httpx
import pytest
from rich.console import Console

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli import __main__ as cli_main
from anime_sama_api.cli import utils
from anime_sama_api.cli.utils import print_selection
from anime_sama_api.langs import LangId, flags
from anime_sama_api.link_resolver import RateLimitedError
from anime_sama_api.season import EpisodeDataUnavailableError, Season
from anime_sama_api.top_level import AnimeSama
from tests.helpers import RecordingConsole, make_sleep_recorder

# --- Bounded search concurrency, empty CLI name refused. ---

SITE_URL = "https://example.test/"
LAST_PAGE = 12  # later pages 2..12: 11 fetches, more than the bound


def _card_html(slug: str, name: str) -> str:
    return (
        f'<div class="as-carte" data-url="/catalogue/{slug}/" '
        f'data-nom="{name}" data-img="https://example.test/{slug}.jpg">'
        f"<h3>{name}</h3></div>"
    )


@pytest.mark.asyncio
async def test_search_fetches_later_pages_with_at_most_five_in_flight():
    in_flight = 0
    peak = 0
    fetched: list[int] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak
        page = int(request.url.params.get("page", "1"))
        fetched.append(page)
        if page == 1:
            links = "".join(
                f'<a href="/catalogue/?search=test&page={num}">{num}</a>'
                for num in range(2, LAST_PAGE + 1)
            )
            return httpx.Response(
                200,
                text="<html><body>"
                + _card_html("alpha", "Alpha")
                + '<div id="list_pagination">'
                + links
                + "</div>"
                + "</body></html>",
            )
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            await asyncio.sleep(0.02)
        finally:
            in_flight -= 1
        return httpx.Response(
            200,
            text="<html><body>"
            + _card_html(f"p{page}", f"Page {page}")
            + "</body></html>",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = await AnimeSama(SITE_URL, client=client).search("test")

    # Bounded at 5, yet still parallel (a sequential fetch peaks at 1).
    assert peak == 5
    assert sorted(fetched) == list(range(1, LAST_PAGE + 1))
    assert [catalogue.name for catalogue in results] == ["Alpha"] + [
        f"Page {page}" for page in range(2, LAST_PAGE + 1)
    ]


@pytest.mark.parametrize("name", ["", "   ", "\t"])
@pytest.mark.asyncio
async def test_cli_refuses_empty_anime_name_without_searching(
    monkeypatch: pytest.MonkeyPatch, name: str
):
    recording = RecordingConsole()
    monkeypatch.setattr(cli_main, "console", recording)
    monkeypatch.setattr(cli_main.cli_utils, "safe_input", lambda *a, **k: name)

    def forbidden_client(**kwargs: object) -> object:
        raise AssertionError("no client/search may start for an empty name")

    monkeypatch.setattr(cli_main, "make_internal_client", forbidden_client)

    assert await cli_main.async_main() is False
    assert "empty" in recording.text().lower()


# --- The search page count must come from the pagination block. ---

SITE_URL_PAGINATION_BLOCK = "https://example.test/"
EXPECTED_CAP = 500

TRAP = (
    '<script>var next = "/catalogue/?search=test&page=999999";</script>'
    '<a href="/catalogue/?search=test&page=999999">piege</a>'
    "<p>page=999999</p>"
)


def _card_html_pagination_block(slug: str, name: str) -> str:
    return (
        f'<div class="as-carte" data-url="/catalogue/{slug}/" '
        f'data-nom="{name}" data-img="https://example.test/{slug}.jpg">'
        f"<h3>{name}</h3></div>"
    )


def _pagination_html(*pages: int) -> str:
    links = "".join(
        f'<a href="/catalogue/?search=test&amp;page={num}">{num}</a>' for num in pages
    )
    return f'<div id="list_pagination">{links}</div>'


def _page1_html(*pages: int, trap: bool = False) -> str:
    return (
        "<html><body>"
        + _card_html_pagination_block("alpha", "Alpha")
        + (TRAP if trap else "")
        + _pagination_html(*pages)
        + "</body></html>"
    )


def _make_handler(page1_html: str, fetched: list[int], max_page: int):
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        fetched.append(page)
        if page > max_page:
            raise AssertionError(f"unexpected fetch of page {page}")
        if page == 1:
            return httpx.Response(200, text=page1_html)
        return httpx.Response(
            200,
            text="<html><body>"
            + _card_html_pagination_block(f"p{page}", f"Page {page}")
            + "</body></html>",
        )

    return handler


@pytest.mark.asyncio
async def test_search_ignores_page_param_outside_pagination():
    fetched: list[int] = []
    handler = _make_handler(_page1_html(2, 3, trap=True), fetched, max_page=3)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = await AnimeSama(SITE_URL_PAGINATION_BLOCK, client=client).search(
            "test"
        )

    assert sorted(fetched) == [1, 2, 3]
    assert [catalogue.name for catalogue in results] == [
        "Alpha",
        "Page 2",
        "Page 3",
    ]


@pytest.mark.asyncio
async def test_search_iter_ignores_page_param_outside_pagination():
    fetched: list[int] = []
    handler = _make_handler(_page1_html(2, 3, trap=True), fetched, max_page=3)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = [
            catalogue
            async for catalogue in AnimeSama(
                SITE_URL_PAGINATION_BLOCK, client=client
            ).search_iter("test")
        ]

    assert fetched == [1, 2, 3]
    assert [catalogue.name for catalogue in results] == [
        "Alpha",
        "Page 2",
        "Page 3",
    ]


@pytest.mark.asyncio
async def test_search_without_pagination_block_fetches_only_first_page():
    fetched: list[int] = []
    page1 = (
        "<html><body>"
        + _card_html_pagination_block("alpha", "Alpha")
        + TRAP
        + "</body></html>"
    )
    handler = _make_handler(page1, fetched, max_page=1)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = await AnimeSama(SITE_URL_PAGINATION_BLOCK, client=client).search(
            "test"
        )

    assert fetched == [1]
    assert [catalogue.name for catalogue in results] == ["Alpha"]


@pytest.mark.asyncio
async def test_search_normal_pagination_unchanged():
    fetched: list[int] = []
    handler = _make_handler(_page1_html(2, 3, 4, 5), fetched, max_page=5)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = await AnimeSama(SITE_URL_PAGINATION_BLOCK, client=client).search(
            "test"
        )

    assert sorted(fetched) == [1, 2, 3, 4, 5]
    assert [catalogue.name for catalogue in results] == ["Alpha"] + [
        f"Page {page}" for page in range(2, 6)
    ]


@pytest.mark.asyncio
async def test_search_caps_last_page_from_pagination_block():
    fetched: list[int] = []
    handler = _make_handler(_page1_html(2, 999999), fetched, max_page=EXPECTED_CAP)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = await AnimeSama(SITE_URL_PAGINATION_BLOCK, client=client).search(
            "test"
        )

    assert sorted(fetched) == list(range(1, EXPECTED_CAP + 1))
    assert len(results) == EXPECTED_CAP


@pytest.mark.asyncio
async def test_search_iter_caps_last_page_from_pagination_block():
    fetched: list[int] = []
    handler = _make_handler(_page1_html(2, 999999), fetched, max_page=EXPECTED_CAP)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = [
            catalogue
            async for catalogue in AnimeSama(
                SITE_URL_PAGINATION_BLOCK, client=client
            ).search_iter("test")
        ]

    assert fetched == list(range(1, EXPECTED_CAP + 1))
    assert len(results) == EXPECTED_CAP


# --- Concurrent search must stream, bounded. ---

SITE_URL_STREAMING_SEARCH = "https://example.test/"
LAST_PAGE_STREAMING_SEARCH = 12
CONCURRENCY = 5  # _SEARCH_PAGE_CONCURRENCY


def _card_html_streaming_search(slug: str, name: str) -> str:
    return (
        f'<div class="as-carte" data-url="/catalogue/{slug}/" '
        f'data-nom="{name}" data-img="https://example.test/{slug}.jpg">'
        f"<h3>{name}</h3></div>"
    )


def _page_html(page: int) -> str:
    html = "<html><body>" + _card_html_streaming_search(f"p{page}", f"Page {page}")
    if page == 1:
        links = "".join(
            f'<a href="/catalogue/?search=test&page={num}">{num}</a>'
            for num in range(2, LAST_PAGE_STREAMING_SEARCH + 1)
        )
        html += '<div id="list_pagination">' + links + "</div>"
    return html + "</body></html>"


class _GatedTransport:
    """Mock transport: later pages block until the test releases them."""

    def __init__(
        self,
        failing_pages: frozenset[int] = frozenset(),
        exploding_pages: frozenset[int] = frozenset(),
    ) -> None:
        self.started: list[int] = []
        self.cancelled: list[int] = []
        self.release = {
            page: asyncio.Event() for page in range(2, LAST_PAGE_STREAMING_SEARCH + 1)
        }
        self.five_started = asyncio.Event()
        self.failing_pages = failing_pages
        self.exploding_pages = exploding_pages

    async def handler(self, request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        if page == 1:
            return httpx.Response(200, text=_page_html(1))
        self.started.append(page)
        if len(self.started) >= CONCURRENCY:
            self.five_started.set()
        try:
            await self.release[page].wait()
        except asyncio.CancelledError:
            self.cancelled.append(page)
            raise
        if page in self.exploding_pages:
            raise RuntimeError(f"boom page {page}")
        if page in self.failing_pages:
            return httpx.Response(404, text="gone")
        return httpx.Response(200, text=_page_html(page))

    def release_all(self) -> None:
        for event in self.release.values():
            event.set()


async def _no_sleep(delay: float) -> None:
    return None


def _search_pages(
    client: httpx.AsyncClient,
) -> AsyncGenerator[list[Catalogue], None]:
    # _search_catalogues is annotated AsyncIterator; the tests also
    # need aclose(), which the async generator provides.
    return cast(
        AsyncGenerator[list[Catalogue], None],
        AnimeSama(
            SITE_URL_STREAMING_SEARCH, client=client, sleep=_no_sleep
        )._search_catalogues("test", concurrent=True),
    )


@pytest.mark.asyncio
async def test_first_page_yielded_before_later_pages_resolve_bounded_window():
    transport = _GatedTransport()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(transport.handler)
    ) as client:
        pages = _search_pages(client)
        first_task = asyncio.ensure_future(anext(pages))
        try:
            await asyncio.wait_for(transport.five_started.wait(), timeout=5)
            # No later page has been released, so none can have
            # resolved; the first page must still be yielded, and at
            # most one concurrency window may have been fetched.
            first = await asyncio.wait_for(asyncio.shield(first_task), timeout=5)
            assert [catalogue.name for catalogue in first] == ["Page 1"]
            assert transport.started == list(range(2, 2 + CONCURRENCY))

            # Complete pages 3..6 out of order while page 2 is still
            # gated: nothing may be yielded out of page order, and the
            # window must not refill past the buffered pages.
            for page in range(3, 2 + CONCURRENCY):
                transport.release[page].set()
            second_task = asyncio.ensure_future(anext(pages))
            await asyncio.sleep(0)
            assert not second_task.done()
            assert transport.started == list(range(2, 2 + CONCURRENCY))

            # Releasing page 2 unblocks it, then the buffered pages
            # follow in order; each consumed page lets exactly one new
            # page into the window.
            transport.release[2].set()
            second = await asyncio.wait_for(second_task, timeout=5)
            assert [catalogue.name for catalogue in second] == ["Page 2"]
            assert len(transport.started) <= 1 + CONCURRENCY

            transport.release_all()
            rest = [page async for page in pages]
            names = [catalogue.name for page in rest for catalogue in page]
            assert names == [
                f"Page {page}" for page in range(3, LAST_PAGE_STREAMING_SEARCH + 1)
            ]
            assert sorted(transport.started) == list(
                range(2, LAST_PAGE_STREAMING_SEARCH + 1)
            )
        finally:
            transport.release_all()
            first_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await first_task
            await pages.aclose()


@pytest.mark.asyncio
async def test_failed_later_page_still_skipped_in_order():
    transport = _GatedTransport(failing_pages=frozenset({3}))
    transport.release_all()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(transport.handler)
    ) as client:
        results = await AnimeSama(
            SITE_URL_STREAMING_SEARCH, client=client, sleep=_no_sleep
        ).search("test")
    assert [catalogue.name for catalogue in results] == ["Page 1", "Page 2"] + [
        f"Page {page}" for page in range(4, LAST_PAGE_STREAMING_SEARCH + 1)
    ]


@pytest.mark.asyncio
async def test_closing_consumer_cancels_in_flight_pages():
    transport = _GatedTransport()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(transport.handler)
    ) as client:
        pages = _search_pages(client)
        first = await asyncio.wait_for(anext(pages), timeout=5)
        assert [catalogue.name for catalogue in first] == ["Page 1"]
        await asyncio.wait_for(transport.five_started.wait(), timeout=5)
        await asyncio.wait_for(pages.aclose(), timeout=5)
        # Every in-flight fetch was cancelled, none left dangling, and
        # no further page was started after the close.
        assert sorted(transport.cancelled) == list(range(2, 2 + CONCURRENCY))
        assert transport.started == list(range(2, 2 + CONCURRENCY))


@pytest.mark.asyncio
async def test_cancelling_consumer_cancels_in_flight_pages():
    transport = _GatedTransport()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(transport.handler)
    ) as client:
        pages = _search_pages(client)
        first = await asyncio.wait_for(anext(pages), timeout=5)
        assert [catalogue.name for catalogue in first] == ["Page 1"]
        await asyncio.wait_for(transport.five_started.wait(), timeout=5)
        consumer = asyncio.ensure_future(anext(pages))
        await asyncio.sleep(0)
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await consumer
        assert sorted(transport.cancelled) == list(range(2, 2 + CONCURRENCY))
        assert transport.started == list(range(2, 2 + CONCURRENCY))


@pytest.mark.asyncio
async def test_unexpected_page_error_propagates_in_page_order():
    transport = _GatedTransport(exploding_pages=frozenset({3}))
    transport.release_all()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(transport.handler)
    ) as client:
        pages = _search_pages(client)
        seen = []
        with pytest.raises(RuntimeError, match="boom page 3"):
            async for page in pages:
                seen.extend(catalogue.name for catalogue in page)
    assert seen == ["Page 1", "Page 2"]


# --- URL validation, bounded language fetches. ---

LANG_IDS = list(get_args(LangId))


# --- URL validation at construction -------------------------------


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


# --- bounded-concurrency language pages --------------------------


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
        if lang_id == "vostfr":
            # Fetched first, alone, to read languesDispo; declaring
            # none triggers the bounded probe of the other ids.
            return httpx.Response(200, text=make_html())
        if len(set(started)) == 6:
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

    # Vostfr went first, then the first bounded batch started; the
    # 429 killed the call and the sibling fetches were cancelled
    # instead of running detached, and languages beyond the bound
    # never started.
    assert started[0] == "vostfr"
    assert sorted(set(started)) == sorted(["vostfr", *LANG_IDS[:5]])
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
        if lang_id == "vostfr":
            # Fetched first, alone, to read languesDispo; declaring
            # none triggers the bounded probe of the other ids.
            return httpx.Response(200, text=make_html())
        if len(set(started)) == 6:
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

    # Vostfr went first, then the bounded batch started, languages
    # beyond it never did, and every in-flight fetch finished its
    # cleanup before the cancellation reached the caller: nothing
    # runs detached.
    assert sorted(set(started)) == sorted(["vostfr", *LANG_IDS[:5]])
    assert sorted(cleaned) == sorted(LANG_IDS[:5])


# --- Catalogue metadata display and parsing. ---

URL = "https://example.test/catalogue/alpha/"


@asynccontextmanager
async def _catalogue(page="", **kwargs):
    def handler(request):
        return httpx.Response(200, text=page)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        yield Catalogue(URL, client=client, **kwargs)


@pytest.mark.asyncio
async def test_fancy_name_is_plain_text(monkeypatch):
    async with (
        _catalogue(
            name="Alpha [2024]", alternative_names=["Alt"], languages={"VF"}
        ) as catalogue,
        _catalogue(name="Beta", languages={"VOSTFR"}) as beta,
    ):
        assert catalogue.fancy_name == f"Alpha [2024] - Alt {flags['VF']}"
        assert str(catalogue) == catalogue.fancy_name
        assert beta.fancy_name == "Beta"

        stream = StringIO()
        console = Console(
            file=stream, force_terminal=True, width=200, color_system="standard"
        )
        monkeypatch.setattr(utils, "print_func", console.print)
        print_selection([catalogue, beta])
        plain = utils.ANSI_ESCAPE.sub("", stream.getvalue())
        assert "Alpha [2024] - Alt" in plain
        assert "bright_black" not in plain
        assert "\x1b[" in stream.getvalue()  # display layer still styles


@pytest.mark.asyncio
async def test_news_decodes_html_entities():
    page = (
        "<div>Actualit\u00e9 : <span>"
        "Pr\u00e9vu &amp; confirm&#233; &#8212; caf&eacute;"
        "</span></div>"
    )
    async with _catalogue(page) as catalogue:
        assert await catalogue.news() == "Pr\u00e9vu & confirm\u00e9 \u2014 caf\u00e9"


@pytest.mark.parametrize(
    "page,expected",
    [
        ('<div class="alert yellow">Attention, public averti</div>', True),
        ('<div class="bg-yellow-100"><strong>public averti</strong></div>', True),
        ("<div id='a' class='x yellow y'>public averti</div>", True),
        ('<div class="yellow">Info</div><p>public averti</p>', False),
        ('<div class="yellow">' + "x" * 1100 + "public averti</div>", False),
        ('<div class="red">public averti</div>', False),
        ("<p>public averti</p>", False),
    ],
)
@pytest.mark.asyncio
async def test_is_mature_bounded_to_yellow_alert(page, expected):
    async with _catalogue(page) as catalogue:
        assert await catalogue.is_mature() is expected
