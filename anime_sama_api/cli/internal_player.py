import ntpath
import os
import subprocess
from typing import Protocol

from rich import print

from anime_sama_api.cli import config as config_module
from anime_sama_api.langs import Lang
from anime_sama_api.link_resolver import LinkError, validate_url

# Players known to accept "--" as end-of-options before the URL.
_DOUBLE_DASH_PLAYERS = {"mpv", "vlc"}


class PlayerLaunchError(RuntimeError):
    """The configured internal player could not be started.

    Raised when ``internal_player_command`` is empty or names a
    program that does not exist; the message names the command so
    the user can fix the setting. A library module never exits the
    process: the CLI catches this error and reports it.
    """


class PlayableEpisode(Protocol):
    """Anything ``play_episode`` can play: it only needs ``best()``.

    ``best()`` returns the first playable URL, or ``None`` when no
    player resolves (``play_episode`` then reports it and returns
    ``None``). Non-skippable resolution failures propagate:
    ``Episode.best()`` raises ``RateLimitedError`` when the site
    rate-limits resolution. ``Episode`` satisfies this protocol.
    """

    def best(self, prefer_languages: list[Lang]) -> str | None: ...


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
            f"Refusing to play invalid player URL: {target!r}"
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


def play_episode(
    episode: PlayableEpisode,
    prefer_languages: list[Lang],
    args: list[str] | None = None,
) -> subprocess.Popen[bytes] | None:
    best = episode.best(prefer_languages)
    if best is None:
        print("[red]No player available")
        return None

    return play_url(best, args)
