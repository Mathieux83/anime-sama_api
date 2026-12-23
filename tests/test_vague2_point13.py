"""Vague 2 point 13: year parentheses and percent-encoded names.

``{release_year_parentheses}`` produced ``Naruto 2002`` instead of
``Naruto (2002)`` (the config validation sample already used
``" (2000)"``), and names derived from URL path segments stayed
percent-encoded (``mon%20anime`` instead of ``mon anime``).
"""

import httpx
import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli.downloader import download
from anime_sama_api.episode import Episode, Languages, Players
from anime_sama_api.season import Season
from tests.helpers import make_fake_youtube_dl

PLAYER_URL = "https://player.example/video-1"


@pytest.mark.parametrize(
    ("ep_year", "series_dir"),
    [(2002, "Naruto (2002)"), (None, "Naruto")],
)
def test_download_release_year_parentheses(monkeypatch, tmp_path, ep_year, series_dir):
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episode = Episode(
        Languages(vostfr=Players([PLAYER_URL])),
        series_name="Naruto",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )

    result = download(
        episode,
        tmp_path,
        episode_path="{series}{release_year_parentheses}/{episode}",
        ep_year=ep_year,
    )

    assert result is True
    outtmpl = fake.instances[0].params["outtmpl"]
    assert outtmpl == str(tmp_path / series_dir / "Episode 1") + ".%(ext)s"


async def test_names_from_url_segments_are_percent_decoded():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    ) as client:
        season = Season(
            "https://example.test/catalogue/mon%20anime/saison%201/",
            client=client,
        )
        catalogue = Catalogue(
            "https://example.test/catalogue/caf%C3%A9%20anime/",
            client=client,
        )
    assert season.name == "saison 1"
    assert season.series_name == "mon anime"
    assert catalogue.name == "caf\u00e9 anime"
