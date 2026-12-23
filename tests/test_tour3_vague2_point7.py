"""Tour 3 vague 2 point 7: concurrent search must stream, bounded.

``_search_catalogues(concurrent=True)`` used to ``gather`` every later
page (pagination capped at 500, bodies capped at 10 MiB) into a list
before the first yield, so peak memory scaled with the whole result
set. It must yield the first page before later pages resolve, keep at
most the existing concurrency window of later pages in flight or
buffered, preserve page order despite out-of-order completion, keep
skipping failed later pages, and cancel in-flight fetches when the
consumer goes away. All synchronisation is event-driven: no sleeps.
"""

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from typing import cast

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.top_level import AnimeSama

SITE_URL = "https://example.test/"
LAST_PAGE = 12
CONCURRENCY = 5  # _SEARCH_PAGE_CONCURRENCY


def _card_html(slug: str, name: str) -> str:
    return (
        f'<div class="as-carte" data-url="/catalogue/{slug}/" '
        f'data-nom="{name}" data-img="https://example.test/{slug}.jpg">'
        f"<h3>{name}</h3></div>"
    )


def _page_html(page: int) -> str:
    html = "<html><body>" + _card_html(f"p{page}", f"Page {page}")
    if page == 1:
        links = "".join(
            f'<a href="/catalogue/?search=test&page={num}">{num}</a>'
            for num in range(2, LAST_PAGE + 1)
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
        self.release = {page: asyncio.Event() for page in range(2, LAST_PAGE + 1)}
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
        AnimeSama(SITE_URL, client=client, sleep=_no_sleep)._search_catalogues(
            "test", concurrent=True
        ),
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
            assert names == [f"Page {page}" for page in range(3, LAST_PAGE + 1)]
            assert sorted(transport.started) == list(range(2, LAST_PAGE + 1))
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
        results = await AnimeSama(SITE_URL, client=client, sleep=_no_sleep).search(
            "test"
        )
    assert [catalogue.name for catalogue in results] == ["Page 1", "Page 2"] + [
        f"Page {page}" for page in range(4, LAST_PAGE + 1)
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
