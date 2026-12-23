"""Tour 4 vague 2 point 11: cancelling playback must not orphan the player.

Ctrl+C (or any cancellation) while ``play_episode`` waits on the
external player (mpv/vlc) used to abandon the child process: the
``asyncio.to_thread(command.wait)`` thread kept waiting but nothing
ever terminated the player. Cancellation must terminate the player,
kill it after a grace delay if it ignores termination, and wait for
it to actually finish before the ``CancelledError`` propagates.
"""

import asyncio
import threading

import pytest

from anime_sama_api.cli import config as config_module
from anime_sama_api.cli import internal_player, play_menu
from tests.helpers import make_config, make_episode


class HangingPlayer:
    """Fake external player: ``wait()`` blocks until terminate/kill."""

    def __init__(self, *, ignore_terminate: bool = False) -> None:
        self.ignore_terminate = ignore_terminate
        self.started = threading.Event()
        self.terminated = threading.Event()
        self.finished = threading.Event()
        self.events: list[str] = []
        self.returncode: int | None = None

    def wait(self) -> int:
        self.started.set()
        self.finished.wait()
        assert self.returncode is not None
        return self.returncode

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.events.append("terminate")
        self.terminated.set()
        if not self.ignore_terminate:
            self.returncode = -15
            self.finished.set()

    def kill(self) -> None:
        self.events.append("kill")
        self.returncode = -9
        self.finished.set()


async def _wait_event(event: threading.Event) -> None:
    await asyncio.wait_for(asyncio.to_thread(event.wait), timeout=5)


async def test_cancelling_play_episode_terminates_player_before_propagating(
    monkeypatch: pytest.MonkeyPatch,
):
    player = HangingPlayer()
    monkeypatch.setattr(internal_player, "open_silent_process", lambda command: player)
    monkeypatch.setattr(
        config_module, "config", make_config(["fake-player"]), raising=False
    )
    episode = make_episode({"lien:11": "https://video.test/1"})

    task = asyncio.create_task(play_menu.play_episode(episode))
    await _wait_event(player.started)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert player.events == ["terminate"]
    assert player.finished.is_set()


async def test_player_ignoring_terminate_is_killed_after_grace_delay():
    player = HangingPlayer(ignore_terminate=True)
    task = asyncio.create_task(
        internal_player.wait_for_player(player, terminate_timeout=0.3)
    )
    await _wait_event(player.started)
    task.cancel()
    await _wait_event(player.terminated)
    # A second Ctrl+C during cleanup must not abandon the player:
    # cancellation still only propagates once the player is dead.
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert player.events == ["terminate", "kill"]
    assert player.finished.is_set()


async def test_wait_for_player_returns_exit_code_when_not_cancelled():
    player = HangingPlayer()
    player.returncode = 0
    player.finished.set()

    assert await internal_player.wait_for_player(player) == 0
    assert player.events == []
