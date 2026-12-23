"""Revue 4 point 5: trailing-dot bans and download media extensions.

A ban entry written with the DNS root dot (``b.test.``) was silently
ignored on every path -- sync, async streaming and async with
``prefer_players`` -- because entries and URL hostnames were compared
raw (lowercased only). Hosts are now compared through ``host_key``,
so the trailing dot (on the entry or on the URL) no longer disguises
the same host, for bans and preferences alike.

Downloads writing only an audio container yt-dlp plausibly produces
(``.m4b``, ``.oga``, ``.ac3``, ``.eac3``, ``.dts``, ``.aiff``,
``.mp2``) used to report failure: those extensions were missing from
the media allowlist. Sidecars still never count as success.
"""

from pathlib import Path
from typing import Any, ClassVar

import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.cli.downloader import download
from anime_sama_api.episode import Episode, Languages, Players
from tests.helpers import FAKE_PAYLOAD, make_episode

OUTCOMES = {
    "lien:11": "https://a.test/11",
    "lien:12": "https://b.test/12",
}
BAN = ["b.test."]


async def test_aconsume_ban_trailing_dot_without_prefer():
    episode = make_episode(dict(OUTCOMES))
    urls = [url async for url in episode.aconsume_player(["VOSTFR"], BAN)]
    assert urls == ["https://a.test/11"]


async def test_aconsume_ban_trailing_dot_with_prefer():
    episode = make_episode(dict(OUTCOMES))
    urls = [
        url
        async for url in episode.aconsume_player(
            ["VOSTFR"], BAN, prefer_players=["a.test"]
        )
    ]
    assert urls == ["https://a.test/11"]


def test_consume_ban_trailing_dot_sync():
    episode = make_episode(dict(OUTCOMES))
    urls = list(episode.consume_player(["VOSTFR"], ban_players=BAN))
    assert urls == ["https://a.test/11"]


def test_ban_matches_trailing_dot_url_host():
    players = Players(["https://a.test/1", "https://b.test./2"])
    assert players.sort_and_filter([], ["b.test"]) == ["https://a.test/1"]


def test_prefer_trailing_dot_ranks_host_first():
    players = Players(["https://a.test/1", "https://b.test/2", "https://c.test/3"])
    assert players.sort_and_filter(["c.test."], []) == [
        "https://c.test/3",
        "https://b.test/2",
        "https://a.test/1",
    ]


def _download_episode() -> Episode:
    return Episode(
        Languages(vostfr=Players(["https://player.example/video-1"])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )


def _writing_youtube_dl(filename: str) -> type[Any]:
    """Fake yt-dlp writing one named file, exit code 0."""

    class WritingYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params):
            self.params = params
            self.urls = []
            WritingYoutubeDL.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def download(self, urls):
            self.urls = list(urls)
            target = Path(self.params["outtmpl"]).parent / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(FAKE_PAYLOAD)
            return 0

    return WritingYoutubeDL


@pytest.mark.parametrize(
    "extension", ["m4b", "oga", "ac3", "eac3", "dts", "aiff", "mp2"]
)
def test_download_audio_container_extension_is_success(
    monkeypatch, tmp_path, extension
):
    fake = _writing_youtube_dl(f"Episode 1.{extension}")
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    assert download(_download_episode(), tmp_path) is True
    assert (tmp_path / f"Episode 1.{extension}").read_bytes() == FAKE_PAYLOAD


@pytest.mark.parametrize("sidecar", ["srt", "txt", "json", "jpg"])
def test_download_sidecar_extension_is_not_success(monkeypatch, tmp_path, sidecar):
    fake = _writing_youtube_dl(f"Episode 1.{sidecar}")
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    assert download(_download_episode(), tmp_path) is False
