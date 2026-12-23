"""Tour 3 vague 1 point 5: a retry must credit session output.

yt-dlp can write the episode file and then fail with a retryable
error. On the retry, ``overwrites=False`` makes yt-dlp skip that
file and return exit code 0 without touching it. Comparing against
a fresh snapshot taken at the start of the retry therefore called
the download a failure even though this download session produced
the file. The snapshot must span the whole ``download`` session:
output produced by an earlier attempt (or an earlier player)
counts, while a neighbour that already existed before the session
still never counts and is never touched.
"""

from pathlib import Path
from typing import Any, ClassVar, Self

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.cli.downloader import download
from anime_sama_api.episode import Episode, Languages, Players
from tests.helpers import FAKE_PAYLOAD

PLAYER_URL = "https://player.example/video-1"
SECOND_PLAYER_URL = "https://player.example/video-2"
RETRYABLE = "HTTPError 503: Service Temporarily Unavailable"
CONTINUE = "Unsupported URL"


def make_episode(urls: list[str]) -> Episode:
    return Episode(
        Languages(vostfr=Players(urls)),
        series_name="Fake Series",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )


def make_write_then_fail_youtube_dl(first_error: str) -> type[Any]:
    """First call writes the output then raises; later calls honour
    ``overwrites=False`` and skip the existing file with exit 0."""

    class WriteThenFailYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params
            self.urls: list[str] = []
            WriteThenFailYoutubeDL.instances.append(self)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

        def download(self, urls: list[str]) -> int:
            self.urls = list(urls)
            target = Path(self.params["outtmpl"].removesuffix(".%(ext)s") + ".mp4")
            if target.exists():
                return 0
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(FAKE_PAYLOAD)
            raise downloader_module.DownloadError(first_error)

    return WriteThenFailYoutubeDL


def test_retry_after_write_then_retryable_error_is_success(
    monkeypatch, tmp_path
) -> None:
    neighbour = tmp_path / "Episode 1.sample.mkv"
    neighbour.write_bytes(b"pre-existing neighbour")
    fake = make_write_then_fail_youtube_dl(RETRYABLE)
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    monkeypatch.setattr(downloader_module.time, "sleep", lambda _delay: None)

    result = download(make_episode([PLAYER_URL]), tmp_path)

    assert result is True
    assert len(fake.instances) == 2
    assert (tmp_path / "Episode 1.mp4").read_bytes() == FAKE_PAYLOAD
    assert neighbour.read_bytes() == b"pre-existing neighbour"


def test_output_from_earlier_player_counts_for_next_player(
    monkeypatch, tmp_path
) -> None:
    neighbour = tmp_path / "Episode 1.sample.mkv"
    neighbour.write_bytes(b"pre-existing neighbour")
    fake = make_write_then_fail_youtube_dl(CONTINUE)
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    result = download(make_episode([PLAYER_URL, SECOND_PLAYER_URL]), tmp_path)

    assert result is True
    assert sorted(instance.urls[0] for instance in fake.instances) == [
        PLAYER_URL,
        SECOND_PLAYER_URL,
    ]
    assert (tmp_path / "Episode 1.mp4").read_bytes() == FAKE_PAYLOAD
    assert neighbour.read_bytes() == b"pre-existing neighbour"


def test_preexisting_neighbours_alone_stay_protected_after_retry(
    monkeypatch, tmp_path
) -> None:
    exact_neighbour = tmp_path / "Episode 1.mkv"
    exact_neighbour.write_bytes(b"already there")
    infix_neighbour = tmp_path / "Episode 1.sample.mkv"
    infix_neighbour.write_bytes(b"sample")

    class FailThenSkipYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params
            FailThenSkipYoutubeDL.instances.append(self)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

        def download(self, urls: list[str]) -> int:
            if len(FailThenSkipYoutubeDL.instances) == 1:
                raise downloader_module.DownloadError(RETRYABLE)
            # overwrites=False: the pre-existing file is skipped.
            return 0

    monkeypatch.setattr(downloader_module, "YoutubeDL", FailThenSkipYoutubeDL)
    monkeypatch.setattr(downloader_module.time, "sleep", lambda _delay: None)

    result = download(make_episode([PLAYER_URL]), tmp_path)

    assert result is False
    assert len(FailThenSkipYoutubeDL.instances) == 2
    assert exact_neighbour.read_bytes() == b"already there"
    assert infix_neighbour.read_bytes() == b"sample"
