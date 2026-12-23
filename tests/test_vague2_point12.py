"""Tour 2 vague 2 point 12: a rate limit must not lose the partial summary.

Play and download batches stop on ``RateLimitedError`` and re-raise it
(the CLI keeps its exit code 2), but first they print what already
played/downloaded, what failed, and what never ran.
"""

import io

import pytest
from rich.console import Console

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.cli import config as config_module
from anime_sama_api.cli import internal_player, play_menu
from anime_sama_api.cli.downloader import multi_download
from anime_sama_api.episode import Episode, Languages, Players
from anime_sama_api.link_resolver import LinkError, RateLimitedError
from tests.helpers import (
    FAKE_PAYLOAD,
    FakeProcess,
    RecordingConsole,
    make_config,
    make_episode,
    make_fake_youtube_dl,
)


async def test_play_rate_limit_prints_partial_summary_and_reraises(
    monkeypatch: pytest.MonkeyPatch,
):
    recording = RecordingConsole()
    monkeypatch.setattr(play_menu, "console", recording, raising=False)
    commands: list[list[str]] = []

    def fake_open(command: list[str]) -> FakeProcess:
        commands.append(list(command))
        return FakeProcess(0)

    monkeypatch.setattr(internal_player, "open_silent_process", fake_open)
    monkeypatch.setattr(
        config_module, "config", make_config(["fake-player"]), raising=False
    )
    episodes = [
        make_episode({"lien:11": "https://video.test/1"}, name="Episode 1", index=1),
        make_episode({"lien:21": LinkError("absent")}, name="Episode 2", index=2),
        make_episode(
            {"lien:31": RateLimitedError("Retry-After: 60")},
            name="Episode 3",
            index=3,
        ),
        make_episode({"lien:41": "https://video.test/4"}, name="Episode 4", index=4),
    ]

    with pytest.raises(RateLimitedError, match="Retry-After: 60"):
        await play_menu.async_main(episodes)

    # Playback stopped at the rate limit: episode 4 was never attempted.
    assert commands == [["fake-player", "https://video.test/1"]]
    text = recording.text()
    assert "Rate limit" in text
    assert "Partial summary: 1 of 4 episode(s) played (Episode 1)" in text
    assert "failed: Episode 2" in text
    assert "not played: Episode 3, Episode 4" in text


def test_download_rate_limit_prints_partial_summary_and_reraises(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    output = io.StringIO()
    monkeypatch.setattr(
        downloader_module, "console", Console(file=output, width=200), raising=False
    )
    failing_url = "https://player.example/video-2"
    fake = make_fake_youtube_dl(failing_urls={failing_url})
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episodes: list[Episode] = [
        Episode(
            Languages(vostfr=Players(["https://player.example/video-1"])),
            series_name="Fake Series",
            season_name="Saison 1",
            _name="Episode 1",
            index=1,
        ),
        Episode(
            Languages(vostfr=Players([failing_url])),
            series_name="Fake Series",
            season_name="Saison 1",
            _name="Episode 2",
            index=2,
        ),
        make_episode(
            {"lien:31": RateLimitedError("Retry-After: 60")},
            name="Episode 3",
            index=3,
        ),
    ]

    with pytest.raises(RateLimitedError, match="Retry-After: 60"):
        multi_download(episodes, tmp_path, concurrent_downloads={"video": 3})

    # The finished download is real and named in the partial summary.
    assert (tmp_path / "Episode 1.mp4").read_bytes() == FAKE_PAYLOAD
    text = output.getvalue()
    assert "Rate limit" in text
    assert "Partial summary: 1 of 3 episode(s) downloaded (Episode 1)" in text
    assert "not downloaded: Episode 2, Episode 3" in text
