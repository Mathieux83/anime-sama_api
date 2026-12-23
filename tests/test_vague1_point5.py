"""Vague 1 point 5: ordinary errors must not dump a traceback.

Disk OSError and path ValueError escaping the download path, a
PermissionError starting the player, and a non-str ``record.msg``
reaching the yt-dlp log filter all used to crash the CLI with a
traceback. Each now surfaces as a clean error (exit code 1, a
``PlayerLaunchError``, a ``False`` download result, or a filtered
log record).
"""

import logging
from pathlib import Path
from typing import Any, Self

import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.cli import __main__ as cli_main
from anime_sama_api.cli import internal_player
from anime_sama_api.cli.downloader import download
from anime_sama_api.cli.error_handling import ydl_log_filter
from anime_sama_api.cli.internal_player import PlayerLaunchError
from anime_sama_api.episode import Episode, Languages, Players
from tests.helpers import RecordingConsole


@pytest.mark.parametrize(
    "error",
    [
        OSError("No space left on device"),
        ValueError("Invalid episode_path: outside download_path"),
    ],
)
def test_main_returns_1_without_traceback_on_ordinary_error(
    monkeypatch: pytest.MonkeyPatch, error: Exception
):
    async def failing() -> bool:
        raise error

    recording = RecordingConsole()
    monkeypatch.setattr(cli_main, "console", recording)
    monkeypatch.setattr(cli_main, "async_main", failing)
    monkeypatch.setattr(cli_main, "install_clean_prompts", lambda: None)

    assert cli_main.main([]) == 1
    assert str(error) in recording.text()
    assert "Traceback" not in recording.text()


def test_open_silent_process_wraps_permission_error(
    monkeypatch: pytest.MonkeyPatch,
):
    def denied_popen(command: list[str], **kwargs: Any) -> None:
        raise PermissionError("Permission denied")

    monkeypatch.setattr(internal_player.subprocess, "Popen", denied_popen)

    with pytest.raises(PlayerLaunchError) as excinfo:
        internal_player.open_silent_process(["mpv", "https://video.test/1"])

    assert "mpv" in str(excinfo.value)
    assert "Permission denied" in str(excinfo.value)


def _ydl_record(level: int, msg: object) -> logging.LogRecord:
    return logging.LogRecord(
        name="yt_dlp",
        level=level,
        pathname="yt_dlp/YoutubeDL.py",
        lineno=1,
        msg=msg,
        args=(),
        exc_info=None,
    )


@pytest.mark.parametrize(
    ("level", "msg", "expected"),
    [
        (logging.WARNING, 12345, True),
        (
            logging.WARNING,
            Exception("Falling back on generic information extractor"),
            False,
        ),
        (logging.ERROR, 12345, True),
        (
            logging.ERROR,
            Exception("[Errno 61] Connection refused"),
            False,
        ),
    ],
)
def test_ydl_log_filter_tolerates_non_str_msg(level: int, msg: object, expected: bool):
    assert ydl_log_filter(_ydl_record(level, msg)) is expected


def test_download_returns_false_on_disk_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    class DiskFullYoutubeDL:
        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

        def download(self, urls: list[str]) -> int:
            raise OSError("No space left on device")

    monkeypatch.setattr(downloader_module, "YoutubeDL", DiskFullYoutubeDL)
    episode = Episode(
        Languages(vostfr=Players(["https://player.example/video-1"])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )

    assert download(episode, tmp_path) is False
