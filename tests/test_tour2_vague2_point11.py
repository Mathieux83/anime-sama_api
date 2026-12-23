"""Tour 2 vague 2 point 11: a preflight OSError must not lose the batch.

Resolving one episode's output path (or scanning/removing its empty
pre-existing output) raising ``OSError`` used to abort the whole
``multi_download`` batch before any result was returned: episodes
already downloaded lost their bilan and the remaining ones never ran.
Each episode is now isolated: it reports ``False``, the others still
download, and the partial bilan keeps the input order.
"""

from pathlib import Path
from typing import Any

import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.cli.downloader import download, multi_download
from anime_sama_api.episode import Episode, Languages, Players
from tests.helpers import make_fake_youtube_dl

PLAYER_URL = "https://player.example/video-1"


def make_episode(name: str, index: int) -> Episode:
    return Episode(
        Languages(vostfr=Players([PLAYER_URL])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name=name,
        index=index,
    )


def make_batch() -> list[Episode]:
    return [make_episode(f"Episode {index}", index) for index in (1, 2, 3)]


def test_multi_download_isolates_preflight_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    real_full_path = downloader_module._episode_full_path

    def flaky_full_path(
        episode: Any, path: Path, episode_path: str, ep_year: int | None
    ) -> Path:
        if episode.name == "Episode 2":
            raise OSError("Too many levels of symbolic links")
        return real_full_path(episode, path, episode_path, ep_year)

    monkeypatch.setattr(downloader_module, "_episode_full_path", flaky_full_path)

    results = multi_download(make_batch(), tmp_path, concurrent_downloads={"video": 3})

    assert results == [True, False, True]
    assert (tmp_path / "Episode 1.mp4").exists()
    assert not (tmp_path / "Episode 2.mp4").exists()
    assert (tmp_path / "Episode 3.mp4").exists()
    assert len(fake.instances) == 2


def test_download_returns_false_on_preflight_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    def broken_full_path(*args: Any, **kwargs: Any) -> Path:
        raise OSError("Too many levels of symbolic links")

    monkeypatch.setattr(downloader_module, "_episode_full_path", broken_full_path)

    assert download(make_episode("Episode 1", 1), tmp_path) is False
    assert fake.instances == []


def test_download_returns_false_when_output_scan_raises_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    real_iterdir = Path.iterdir

    def denied_iterdir(self: Path) -> Any:
        if self == tmp_path:
            raise PermissionError("Permission denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", denied_iterdir)

    assert download(make_episode("Episode 1", 1), tmp_path) is False
    assert fake.instances == []


def test_download_returns_false_when_empty_output_unlink_raises_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    (tmp_path / "Episode 1.mp4").write_bytes(b"")
    real_unlink = Path.unlink

    def denied_unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name == "Episode 1.mp4":
            raise PermissionError("Permission denied")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", denied_unlink)

    assert download(make_episode("Episode 1", 1), tmp_path) is False
    assert fake.instances == []


def test_multi_download_keeps_partial_bilan_on_episode_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def flaky_download(episode: Episode, *args: Any, **kwargs: Any) -> bool:
        if episode.name == "Episode 2":
            raise OSError("Input/output error")
        return True

    monkeypatch.setattr(downloader_module, "download", flaky_download)

    results = multi_download(make_batch(), tmp_path, concurrent_downloads={"video": 3})

    assert results == [True, False, True]
