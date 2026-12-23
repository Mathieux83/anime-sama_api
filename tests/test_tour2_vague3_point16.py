"""Tour 2 vague 3 point 16: lean dedup, bounded season Retry-After."""

import logging

import httpx
import pytest

from anime_sama_api.link_resolver import RateLimitedError
from anime_sama_api.season import Season
from anime_sama_api.top_level import _checked_types, _next_url
from tests.helpers import make_sleep_recorder

pytest_plugins = ("pytest_asyncio",)


@pytest.mark.asyncio
async def test_season_retry_after_header_is_truncated():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "9" * 5000})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(
            "https://example.test/catalogue/series/saison1/",
            client=client,
            sleep=fake_sleep,
        )
        with pytest.raises(RateLimitedError) as caught:
            await season.episodes()

    message = str(caught.value)
    assert message.startswith("Rate limited while loading HTML. Retry-After: ")
    assert "truncated" in message
    assert len(message) <= 300


def test_transfer_anchor_with_markup_and_entities_still_detected():
    response = httpx.Response(
        200,
        text=(
            '<a href="https://example.test/next/">'
            "<span>ACCEDER</span> &#224; <b>Anime-Sama</b></a>"
        ),
        request=httpx.Request("GET", "https://provider.test/"),
    )
    assert _next_url(response) == "https://example.test/next/"


def test_checked_types_warns_once_per_unknown_with_safe_url(caplog):
    url = "https://user:secret@example.test/catalogue/x/?token=abc"
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
        checked = _checked_types(["Anime", "Bogus", "Film"], url)

    assert checked == ["Anime", "Film"]
    assert "Bogus" in caplog.text
    assert "https://example.test/catalogue/x/" in caplog.text
    assert "secret" not in caplog.text
    assert "abc" not in caplog.text
