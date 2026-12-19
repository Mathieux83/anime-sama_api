"""CLI entry point: the ``download = false`` branch and exit codes.

The seam under test is ``cli.__main__`` (``async_main`` / ``main``).
Search, catalogue and selection collaborators are replaced by doubles
mirroring their real contracts; resolution runs through
``DeferredPlayers`` with the shared resolver double from
``tests/helpers.py``, and only the OS process is faked, at
``internal_player``'s seam.
"""

from importlib import metadata

import pytest

import anime_sama_api
from anime_sama_api.cli import __main__ as cli_main
from anime_sama_api.cli import config as config_module
from anime_sama_api.cli import internal_player, play_menu
from anime_sama_api.cli.internal_player import PlayerLaunchError
from anime_sama_api.episode import Episode
from tests.helpers import FakeProcess, RecordingConsole, make_config, make_episode


class FakeClient:
    """Async-context-manager double for ``make_internal_client``."""

    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc_info: object) -> bool:
        return False


async def test_async_main_with_download_false_plays_selected_episodes(
    monkeypatch: pytest.MonkeyPatch,
):
    episodes = [
        make_episode({"lien:1": "https://video.test/1"}, name="Episode 1", index=1),
        make_episode({"lien:2": "https://video.test/2"}, name="Episode 2", index=2),
    ]

    class FakeSeason:
        name = "Saison 1"
        series_name = "Test"

        async def episodes(self) -> list[Episode]:
            return episodes

    class FakeCatalogue:
        async def seasons(self) -> list[FakeSeason]:
            return [FakeSeason()]

        async def year(self) -> int:
            return 2024

    class FakeAnimeSama:
        def __init__(self, url: str, client: object) -> None:
            self.url = url

        async def search(self, query: str) -> list[FakeCatalogue]:
            return [FakeCatalogue()]

    commands: list[list[str]] = []

    def fake_open(command: list[str]) -> FakeProcess:
        commands.append(list(command))
        return FakeProcess()

    monkeypatch.setattr(cli_main, "console", RecordingConsole())
    monkeypatch.setattr(play_menu, "console", RecordingConsole(), raising=False)
    monkeypatch.setattr(config_module, "config", make_config(), raising=False)
    monkeypatch.setattr(cli_main.cli_utils, "safe_input", lambda *a, **k: "Test")
    monkeypatch.setattr(
        cli_main.cli_utils, "select_one", lambda choices, **k: choices[0]
    )
    monkeypatch.setattr(
        cli_main.cli_utils,
        "select_range",
        lambda choices, **k: list(choices),
    )
    monkeypatch.setattr(cli_main, "make_internal_client", lambda **k: FakeClient())
    monkeypatch.setattr(cli_main, "AnimeSama", FakeAnimeSama)
    monkeypatch.setattr(internal_player, "open_silent_process", fake_open)

    assert await cli_main.async_main() is True
    assert commands == [
        ["fake-player", "https://video.test/1"],
        ["fake-player", "https://video.test/2"],
    ]


def test_main_returns_1_when_player_is_missing(monkeypatch: pytest.MonkeyPatch):
    async def missing_player() -> bool:
        raise PlayerLaunchError("Player not found: mpv")

    recording = RecordingConsole()
    monkeypatch.setattr(cli_main, "console", recording)
    monkeypatch.setattr(cli_main, "async_main", missing_player)
    # install_clean_prompts swaps utils' prompt functions process-wide
    # and irreversibly; these tests pin exit codes, not prompt styling.
    monkeypatch.setattr(cli_main, "install_clean_prompts", lambda: None)

    assert cli_main.main([]) == 1
    assert "mpv" in recording.text()


def test_version_flag_prints_package_version_and_exits_zero(
    capsys: pytest.CaptureFixture[str],
):
    with pytest.raises(SystemExit) as excinfo:
        cli_main.main(["--version"])

    assert excinfo.value.code == 0
    assert metadata.version("anime-sama-cli-api") in capsys.readouterr().out


def test_help_flag_prints_usage_and_exits_zero(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as excinfo:
        cli_main.main(["--help"])

    assert excinfo.value.code == 0
    assert "usage" in capsys.readouterr().out.lower()


def test_unknown_argument_exits_two(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as excinfo:
        cli_main.main(["--bogus"])

    assert excinfo.value.code == 2
    assert "usage" in capsys.readouterr().err.lower()


def test_package_entry_point_delegates_argv(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as excinfo:
        anime_sama_api.main(["--version"])

    assert excinfo.value.code == 0
    assert metadata.version("anime-sama-cli-api") in capsys.readouterr().out


def test_main_without_arguments_returns_zero_when_async_main_succeeds(
    monkeypatch: pytest.MonkeyPatch,
):
    async def played() -> bool:
        return True

    monkeypatch.setattr(cli_main, "async_main", played)
    monkeypatch.setattr(cli_main, "install_clean_prompts", lambda: None)

    assert cli_main.main([]) == 0
