"""Tour 4 vague 2 point 7: download success needs a media allowlist.

A non-media file written by yt-dlp (an HTML error page saved as
``.html``, a ``.bin``/``.exe`` blob, a ``.txt`` sidecar) must not
count as a successful download; only a known media container does.
"""

from pathlib import Path
from typing import Any, ClassVar

import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.cli.downloader import download
from anime_sama_api.episode import Episode, Languages, Players

PLAYER_URL = "https://player.example/video-1"


def make_episode():
    return Episode(
        Languages(vostfr=Players([PLAYER_URL])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )


def make_writing_youtube_dl(filename: str):
    """Fake yt-dlp writing one named non-empty file, exit code 0."""

    class WritingYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params):
            self.params = params
            WritingYoutubeDL.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def download(self, urls):
            target = Path(self.params["outtmpl"]).parent / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"not-necessarily-a-video")
            return 0

    return WritingYoutubeDL


@pytest.mark.parametrize("extension", ["html", "bin", "exe", "txt"])
def test_non_media_output_is_not_success(monkeypatch, tmp_path, extension):
    fake = make_writing_youtube_dl(f"Episode 1.{extension}")
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode(), tmp_path) is False
    # The file is left alone: only the verdict changes.
    assert (tmp_path / f"Episode 1.{extension}").read_bytes()


@pytest.mark.parametrize("extension", ["mkv", "mp4", "f4v"])
def test_media_output_is_success(monkeypatch, tmp_path, extension):
    fake = make_writing_youtube_dl(f"Episode 1.{extension}")
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode(), tmp_path) is True


def test_media_and_sidecar_extensions_are_disjoint():
    # Sidecars can never become success by joining the allowlist.
    assert not (
        downloader_module._MEDIA_EXTENSIONS & downloader_module._SIDECAR_EXTENSIONS
    )
