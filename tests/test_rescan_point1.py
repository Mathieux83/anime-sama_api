"""Rescan point 1: the search page count must come from the pagination block.

``search``/``search_iter`` used ``re.findall`` on ``page=<digits>`` over
the whole page: a stray ``page=999999`` outside the pagination (script,
card, footer link) made ``search`` create 999998 fetch tasks. Only links
inside the real pagination block (``#list_pagination`` on the site) may
count, and the last page is capped at a sane bound.
"""

import asyncio

import httpx
import pytest

from anime_sama_api.top_level import AnimeSama

SITE_URL = "https://example.test/"
EXPECTED_CAP = 500

TRAP = (
    '<script>var next = "/catalogue/?search=test&page=999999";</script>'
    '<a href="/catalogue/?search=test&page=999999">piege</a>'
    "<p>page=999999</p>"
)


def _card_html(slug: str, name: str) -> str:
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
        + _card_html("alpha", "Alpha")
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
            + _card_html(f"p{page}", f"Page {page}")
            + "</body></html>",
        )

    return handler


@pytest.fixture
def gather_sizes(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Record asyncio.gather fan-out; fuse against a task explosion.

    If the regression returns, search() would hand gather ~1M coroutines:
    the fuse fails the test immediately instead of creating them.
    """
    sizes: list[int] = []
    real_gather = asyncio.gather

    def guarded_gather(*aws, **kwargs):
        sizes.append(len(aws))
        if len(aws) > 1000:
            for aw in aws:
                aw.close()
            raise AssertionError(f"gather explosion: {len(aws)} fetch tasks")
        return real_gather(*aws, **kwargs)

    monkeypatch.setattr(asyncio, "gather", guarded_gather)
    return sizes


@pytest.mark.asyncio
async def test_search_ignores_page_param_outside_pagination(gather_sizes):
    fetched: list[int] = []
    handler = _make_handler(_page1_html(2, 3, trap=True), fetched, max_page=3)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = await AnimeSama(SITE_URL, client=client).search("test")

    assert sorted(fetched) == [1, 2, 3]
    assert all(size <= 5 for size in gather_sizes)  # bounded window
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
            async for catalogue in AnimeSama(SITE_URL, client=client).search_iter(
                "test"
            )
        ]

    assert fetched == [1, 2, 3]
    assert [catalogue.name for catalogue in results] == [
        "Alpha",
        "Page 2",
        "Page 3",
    ]


@pytest.mark.asyncio
async def test_search_without_pagination_block_fetches_only_first_page(
    gather_sizes,
):
    fetched: list[int] = []
    page1 = "<html><body>" + _card_html("alpha", "Alpha") + TRAP + "</body></html>"
    handler = _make_handler(page1, fetched, max_page=1)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = await AnimeSama(SITE_URL, client=client).search("test")

    assert fetched == [1]
    assert all(size <= 5 for size in gather_sizes)
    assert [catalogue.name for catalogue in results] == ["Alpha"]


@pytest.mark.asyncio
async def test_search_normal_pagination_unchanged(gather_sizes):
    fetched: list[int] = []
    handler = _make_handler(_page1_html(2, 3, 4, 5), fetched, max_page=5)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = await AnimeSama(SITE_URL, client=client).search("test")

    assert sorted(fetched) == [1, 2, 3, 4, 5]
    assert all(size <= 5 for size in gather_sizes)
    assert [catalogue.name for catalogue in results] == ["Alpha"] + [
        f"Page {page}" for page in range(2, 6)
    ]


@pytest.mark.asyncio
async def test_search_caps_last_page_from_pagination_block(gather_sizes):
    fetched: list[int] = []
    handler = _make_handler(_page1_html(2, 999999), fetched, max_page=EXPECTED_CAP)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = await AnimeSama(SITE_URL, client=client).search("test")

    assert sorted(fetched) == list(range(1, EXPECTED_CAP + 1))
    assert all(size <= 5 for size in gather_sizes)
    assert len(results) == EXPECTED_CAP


@pytest.mark.asyncio
async def test_search_iter_caps_last_page_from_pagination_block():
    fetched: list[int] = []
    handler = _make_handler(_page1_html(2, 999999), fetched, max_page=EXPECTED_CAP)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = [
            catalogue
            async for catalogue in AnimeSama(SITE_URL, client=client).search_iter(
                "test"
            )
        ]

    assert fetched == list(range(1, EXPECTED_CAP + 1))
    assert len(results) == EXPECTED_CAP
