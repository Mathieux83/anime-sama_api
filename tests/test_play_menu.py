"""Play mode (``download = false``): sequential playback, explicit failures.

The seams under test are the public play surface
(``play_menu.async_main`` / ``play_episode``) and the player seam
(``internal_player.open_silent_process``). Resolution runs for real
through ``DeferredPlayers`` with the shared resolver double from
``tests/helpers.py``; only the OS process is replaced, by a fake
recording the command it was asked to start and reporting a chosen
exit code.
"""

import pytest

from anime_sama_api.cli import config as config_module
from anime_sama_api.cli import internal_player, play_menu
from anime_sama_api.cli.config import PlayersConfig
from anime_sama_api.cli.internal_player import PlayerLaunchError
from anime_sama_api.link_resolver import LinkError
from tests.helpers import FakeProcess, RecordingConsole, make_config, make_episode


@pytest.fixture
def console(monkeypatch: pytest.MonkeyPatch) -> RecordingConsole:
    recording = RecordingConsole()
    monkeypatch.setattr(play_menu, "console", recording, raising=False)
    return recording


@pytest.fixture
def player(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Install the fake player process; return the recorded commands."""
    commands: list[list[str]] = []

    def fake_open(command: list[str]) -> FakeProcess:
        commands.append(list(command))
        return FakeProcess(0)

    monkeypatch.setattr(internal_player, "open_silent_process", fake_open)
    monkeypatch.setattr(
        config_module, "config", make_config(["fake-player"]), raising=False
    )
    return commands


async def test_play_mode_plays_every_selected_episode_in_order(player, console):
    episodes = [
        make_episode({"lien:11": "https://video.test/1"}, name="Episode 1", index=1),
        make_episode({"lien:21": "https://video.test/2"}, name="Episode 2", index=2),
    ]

    assert await play_menu.async_main(episodes) is True
    assert player == [
        ["fake-player", "https://video.test/1"],
        ["fake-player", "https://video.test/2"],
    ]
    assert "Playing episode 1/2: Episode 1" in console.text()
    assert "Playing episode 2/2: Episode 2" in console.text()


async def test_episode_without_resolved_url_is_reported_and_playback_continues(
    player, console
):
    episodes = [
        make_episode({"lien:11": LinkError("absent")}, name="Episode 1", index=1),
        make_episode({"lien:21": "https://video.test/2"}, name="Episode 2", index=2),
    ]

    assert await play_menu.async_main(episodes) is False
    assert player == [["fake-player", "https://video.test/2"]]
    assert "Episode 1" in console.text()
    assert "could not be played" in console.text()


async def test_player_failure_is_reported_and_returns_false(
    monkeypatch: pytest.MonkeyPatch, console
):
    commands: list[list[str]] = []
    exit_codes = {"https://video.test/1": 1, "https://video.test/2": 0}

    def fake_open(command: list[str]) -> FakeProcess:
        commands.append(list(command))
        return FakeProcess(exit_codes[command[-1]])

    monkeypatch.setattr(internal_player, "open_silent_process", fake_open)
    monkeypatch.setattr(
        config_module, "config", make_config(["fake-player"]), raising=False
    )
    episodes = [
        make_episode({"lien:11": "https://video.test/1"}, name="Episode 1", index=1),
        make_episode({"lien:21": "https://video.test/2"}, name="Episode 2", index=2),
    ]

    assert await play_menu.async_main(episodes) is False
    assert commands == [
        ["fake-player", "https://video.test/1"],
        ["fake-player", "https://video.test/2"],
    ]
    assert "Episode 1" in console.text()
    assert "could not be played" in console.text()


def test_missing_player_raises_player_not_found_error():
    with pytest.raises(PlayerLaunchError) as excinfo:
        internal_player.open_silent_process(
            ["definitely-missing-player-xyz", "https://video.test/1"]
        )
    assert "definitely-missing-player-xyz" in str(excinfo.value)


async def test_empty_player_command_raises_before_launch(
    monkeypatch: pytest.MonkeyPatch, console
):
    def forbidden_open(command: list[str]) -> FakeProcess:
        raise AssertionError("no process must be started without a player command")

    monkeypatch.setattr(internal_player, "open_silent_process", forbidden_open)
    monkeypatch.setattr(config_module, "config", make_config([]), raising=False)
    episode = make_episode({"lien:11": "https://video.test/1"}, name="Episode 1")

    with pytest.raises(PlayerLaunchError):
        await play_menu.async_main([episode])


async def test_play_prefers_host_first_and_keeps_bans(
    monkeypatch: pytest.MonkeyPatch, console
):
    commands: list[list[str]] = []
    exit_codes = {"https://b.com/2": 1, "https://a.com/1": 0}

    def fake_open(command: list[str]) -> FakeProcess:
        commands.append(list(command))
        return FakeProcess(exit_codes[command[-1]])

    monkeypatch.setattr(internal_player, "open_silent_process", fake_open)
    config = make_config(["fake-player"])
    config.players_config = PlayersConfig(prefers=["b.com"], bans=["c.com"])
    monkeypatch.setattr(config_module, "config", config, raising=False)
    episode = make_episode(
        {
            "lien:1": "https://a.com/1",
            "lien:2": "https://b.com/2",
            "lien:3": "https://c.com/3",
        }
    )

    assert await play_menu.play_episode(episode) is True
    # b.com (preferred) is tried before a.com; banned c.com never is.
    assert commands == [
        ["fake-player", "https://b.com/2"],
        ["fake-player", "https://a.com/1"],
    ]


async def test_play_falls_back_when_preferred_host_fails_to_resolve(
    player, console, monkeypatch: pytest.MonkeyPatch
):
    config = make_config(["fake-player"])
    config.players_config = PlayersConfig(prefers=["b.com"], bans=[])
    monkeypatch.setattr(config_module, "config", config, raising=False)
    episode = make_episode({"lien:1": "https://a.com/1", "lien:2": LinkError("absent")})

    assert await play_menu.play_episode(episode) is True
    assert player == [["fake-player", "https://a.com/1"]]
