"""CLI entry point: the ``download = false`` branch and exit codes.

The seam under test is ``cli.__main__`` (``async_main`` / ``main``).
Search, catalogue and selection collaborators are replaced by doubles
mirroring their real contracts; resolution runs through
``DeferredPlayers`` with the shared resolver double from
``tests/helpers.py``, and only the OS process is faked, at
``internal_player``'s seam.
"""

import importlib
import sys
from importlib import metadata
from pathlib import Path
from typing import cast

import pytest

import anime_sama_api
from anime_sama_api.cli import __main__ as cli_main
from anime_sama_api.cli import config as config_module
from anime_sama_api.cli import internal_player, play_menu
from anime_sama_api.cli.internal_player import PlayerLaunchError
from anime_sama_api.cli.utils import EmptySelectionError
from anime_sama_api.episode import Episode
from anime_sama_api.season import EpisodeDataUnavailableError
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


def test_main_returns_1_without_traceback_on_unparseable_episode_data(
    monkeypatch: pytest.MonkeyPatch,
):
    async def unparseable() -> bool:
        raise EpisodeDataUnavailableError(
            "Unsupported episode name format 'fonctionInconnue' for test - "
            "saison1 (https://example.test/catalogue/test/saison1/vostfr/)."
        )

    recording = RecordingConsole()
    monkeypatch.setattr(cli_main, "console", recording)
    monkeypatch.setattr(cli_main, "async_main", unparseable)
    monkeypatch.setattr(cli_main, "install_clean_prompts", lambda: None)

    assert cli_main.main([]) == 1
    assert "fonctionInconnue" in recording.text()
    assert "Traceback" not in recording.text()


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


def test_main_returns_1_on_empty_selection(monkeypatch: pytest.MonkeyPatch):
    async def empty_selection() -> bool:
        raise EmptySelectionError("No result.")

    recording = RecordingConsole()
    monkeypatch.setattr(cli_main, "console", recording)
    monkeypatch.setattr(cli_main, "async_main", empty_selection)
    monkeypatch.setattr(cli_main, "install_clean_prompts", lambda: None)

    assert cli_main.main([]) == 1
    assert "No result" in recording.text()


async def test_async_main_with_no_episodes_raises_empty_selection(
    monkeypatch: pytest.MonkeyPatch,
):
    class FakeSeason:
        name = "Saison 1"
        series_name = "Test"

        async def episodes(self) -> list[Episode]:
            return []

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

    monkeypatch.setattr(cli_main, "console", RecordingConsole())
    monkeypatch.setattr(config_module, "config", make_config(), raising=False)
    monkeypatch.setattr(cli_main.cli_utils, "safe_input", lambda *a, **k: "Test")
    # The real selection helpers run here; keep their printing inert
    # (other test modules swap print_func process-wide).
    monkeypatch.setattr(cli_main.cli_utils, "print_func", lambda *a, **k: None)
    monkeypatch.setattr(cli_main, "make_internal_client", lambda **k: FakeClient())
    monkeypatch.setattr(cli_main, "AnimeSama", FakeAnimeSama)

    with pytest.raises(EmptySelectionError):
        await cli_main.async_main()


def test_cli_entry_points_without_cli_extra_raise_instead_of_exiting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    # Blocking rich (a [cli] extra dependency) and dropping the cached
    # downloader simulates an install without the [cli] extra; reloading
    # the package re-runs its fallback branch.
    monkeypatch.delitem(sys.modules, "anime_sama_api.cli.downloader", raising=False)
    monkeypatch.setitem(sys.modules, "rich", None)
    importlib.reload(anime_sama_api)
    # The fallback raises before touching its arguments, so stand-ins
    # cast to the real types keep the call sites type-correct.
    episode = cast("anime_sama_api.Episode", object())
    try:
        with pytest.raises(ImportError, match=r"anime-sama-cli-api\[cli\]") as excinfo:
            anime_sama_api.download(episode, Path("."))

        assert type(excinfo.value).__name__ == "CliExtraMissingError"
        with pytest.raises(ImportError, match=r"anime-sama-cli-api\[cli\]"):
            anime_sama_api.multi_download([episode], Path("."))

        assert anime_sama_api.main([]) == 1
        assert "anime-sama-cli-api[cli]" in capsys.readouterr().out
    finally:
        monkeypatch.undo()
        importlib.reload(anime_sama_api)


@pytest.mark.parametrize(
    "toml_text",
    [
        # Unbalanced quote in internal_player_command (ConfigError).
        "internal_player_command = '\"mpv'\n",
        # Kept key with a wrong type (ConfigError, file left intact).
        'download = "false"\n',
    ],
)
def test_main_returns_1_without_traceback_on_bad_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, toml_text: str
):
    system_dir = tmp_path / "system-config"
    system_dir.mkdir()
    (system_dir / "config.toml").write_text(toml_text, encoding="utf-8")
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config_module, "_config", None)
    # Earlier tests may leave a restored ``config`` attribute in the
    # module dict, shadowing the lazy ``__getattr__`` loader.
    if "config" in config_module.__dict__:
        monkeypatch.delitem(config_module.__dict__, "config")

    recording = RecordingConsole()
    monkeypatch.setattr(cli_main, "console", recording)
    monkeypatch.setattr(cli_main, "install_clean_prompts", lambda: None)
    monkeypatch.setattr(cli_main.cli_utils, "safe_input", lambda *a, **k: "Test")

    assert cli_main.main([]) == 1
    assert "Error" in recording.text()
    assert "Traceback" not in recording.text()


def test_main_without_arguments_returns_zero_when_async_main_succeeds(
    monkeypatch: pytest.MonkeyPatch,
):
    async def played() -> bool:
        return True

    monkeypatch.setattr(cli_main, "async_main", played)
    monkeypatch.setattr(cli_main, "install_clean_prompts", lambda: None)

    assert cli_main.main([]) == 0
