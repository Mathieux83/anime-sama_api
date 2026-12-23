"""Audit point 6: bounded search concurrency, empty CLI name refused.

``AnimeSama.search`` used to fetch every later result page at once
(unbounded ``asyncio.gather``), inviting HTTP 429s whose pages were
then skipped after retries. It must fetch at most 5 pages in flight.
The CLI used to pass an empty anime name straight to ``search("")``,
i.e. request the whole catalogue; it must refuse before any client
or search starts. (The API-level ``search("")`` stays available:
``all_catalogues`` relies on it.)
"""

import asyncio

import httpx
import pytest

from anime_sama_api.cli import __main__ as cli_main
from anime_sama_api.top_level import AnimeSama
from tests.helpers import RecordingConsole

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
