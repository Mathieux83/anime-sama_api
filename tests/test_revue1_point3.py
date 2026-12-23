"""Revue 1 point 3: giant digit counters are bounded, never ValueError."""

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.episode import Episode, Languages, Players

GIANT = "9" * 5000


def _catalogue(page: str) -> Catalogue:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=page))
    return Catalogue(
        "https://example.test/catalogue/one/",
        client=httpx.AsyncClient(transport=transport),
    )


def _infos(label: str, value: str) -> str:
    return f'<dl class="oe-infos"><dt>{label}</dt><dd>{value}</dd></dl>'


async def test_episode_count_giant_digits_returns_none():
    catalogue = _catalogue(_infos("Épisodes", GIANT))
    assert await catalogue.episode_count() is None


async def test_chapter_count_giant_digits_returns_none():
    catalogue = _catalogue(_infos("Chapitres", GIANT))
    with pytest.warns(DeprecationWarning, match="chapter_count is deprecated"):
        assert await catalogue.chapter_count() is None


async def test_episode_count_bounded_at_nine_digits():
    assert (
        await _catalogue(_infos("Épisodes", "999999999")).episode_count() == 999999999
    )
    assert await _catalogue(_infos("Épisodes", "1000000000")).episode_count() is None


def _episode(season_name: str) -> Episode:
    return Episode(
        Languages({"vostfr": Players(["https://a.test/1"])}),
        series_name="Test",
        season_name=season_name,
    )


def test_season_number_giant_digits_falls_back_to_zero():
    episode = _episode(f"Saison {GIANT}")
    assert episode.season_number == 0
    assert episode.short_name == "Test S00E01"


def test_season_number_bounded_at_nine_digits():
    assert _episode("Saison 999999999").season_number == 999999999
    assert _episode("Saison 1000000000").season_number == 0
