import asyncio
import contextlib
import ntpath
import os
import subprocess
from typing import Protocol

from ..link_resolver import LinkError, validate_url
from ..site_http import _safe_url
from . import config as config_module

# Players known to accept "--" as end-of-options before the URL.
_DOUBLE_DASH_PLAYERS = {"mpv", "vlc"}


class PlayerLaunchError(RuntimeError):
    """The configured internal player could not be started.

    Raised when ``internal_player_command`` is empty or names a
    program that does not exist; the message names the command so
    the user can fix the setting. A library module never exits the
    process: the CLI catches this error and reports it.
    """


def open_silent_process(command: list[str]) -> subprocess.Popen[bytes]:
    if not command:
        raise PlayerLaunchError("No player command was given to start.")
    try:
        if os.name in ("nt", "dos"):
            return subprocess.Popen(command)
        else:
            return subprocess.Popen(
                command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )

    except FileNotFoundError as exc:
        raise PlayerLaunchError(
            f"Player not found: {command[0]}. "
            "Check the internal_player_command setting."
        ) from exc
    except OSError as exc:
        raise PlayerLaunchError(
            f"Could not start player {command[0]}: {exc}. "
            "Check the internal_player_command setting."
        ) from exc


def _player_command(target: str, args: list[str] | None) -> list[str]:
    base_command = config_module.config.internal_player_command
    if not base_command:
        raise PlayerLaunchError(
            "No internal player is configured: internal_player_command is empty."
        )
    try:
        validate_url(target)
    except (LinkError, ValueError) as exc:
        # Refuses file:/javascript: and any option-like "-..." target,
        # whatever the configured player supports.
        raise PlayerLaunchError(
            f"Refusing to play invalid player URL: {_safe_url(target)!r}"
        ) from exc
    player_command = base_command + (args or [])
    program = ntpath.splitext(ntpath.basename(base_command[0]))[0].lower()
    if program in _DOUBLE_DASH_PLAYERS and player_command[-1] != "--":
        player_command.append("--")
    player_command.append(target)
    return player_command


def play_url(url: str, args: list[str] | None = None) -> subprocess.Popen[bytes]:
    """Start the configured player on an already-resolved URL."""
    return open_silent_process(_player_command(url, args))


class _PlayerProcess(Protocol):
    """The slice of ``subprocess.Popen`` playback waiting needs."""

    def wait(self) -> int: ...

    def poll(self) -> int | None: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...


async def _stop_player(
    process: _PlayerProcess,
    wait_task: asyncio.Task[int],
    terminate_timeout: float,
) -> None:
    """Terminate the player, kill it after the grace delay, wait it out."""
    if process.poll() is None:
        with contextlib.suppress(OSError):
            process.terminate()
        try:
            await asyncio.wait_for(asyncio.shield(wait_task), terminate_timeout)
            return
        except TimeoutError:
            pass
        if process.poll() is None:
            with contextlib.suppress(OSError):
                process.kill()
    with contextlib.suppress(Exception):
        await wait_task


async def wait_for_player(
    process: _PlayerProcess, terminate_timeout: float = 5.0
) -> int:
    """Wait for the external player and return its exit code.

    Cancelling the wait (Ctrl+C) must not orphan the player: it is
    terminated, killed after ``terminate_timeout`` seconds if it
    ignores termination, and waited for before the
    ``CancelledError`` propagates. A second cancellation during
    that cleanup is absorbed until the player is actually dead.
    """
    wait_task = asyncio.ensure_future(asyncio.to_thread(process.wait))
    try:
        return await asyncio.shield(wait_task)
    except asyncio.CancelledError:
        cleanup = asyncio.ensure_future(
            _stop_player(process, wait_task, terminate_timeout)
        )
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                continue
        if not cleanup.cancelled():
            cleanup.exception()  # retrieved; cancellation wins
        raise
