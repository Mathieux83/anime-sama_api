import os
import subprocess
import sys
from pathlib import Path
from typing import Protocol

from rich import print

from anime_sama_api.cli import config as config_module
from anime_sama_api.langs import Lang


class PlayableEpisode(Protocol):
    """Anything ``play_episode`` can play: it only needs ``best()``.

    ``Episode`` satisfies this, and so does the resolved-URL wrapper
    built by the play menu.
    """

    def best(self, prefer_languages: list[Lang]) -> str | None: ...


def open_silent_process(command: list[str]) -> subprocess.Popen[bytes]:
    try:
        if os.name in ("nt", "dos"):
            return subprocess.Popen(command)
        else:
            return subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )

    except FileNotFoundError as e:
        print(f"[red]Error: {e}")
        sys.exit(404)


def play_episode(
    episode: PlayableEpisode,
    prefer_languages: list[Lang],
    args: list[str] | None = None,
) -> subprocess.Popen[bytes] | None:
    best = episode.best(prefer_languages)
    if best is None:
        print("[red]No player available")
        return None

    player_command = config_module.config.internal_player_command + [best]
    if args is not None:
        player_command += args

    # Check by the caller
    # if isinstance(self._sub_proc, sp.Popen):
    #     self.kill_player()

    return open_silent_process(player_command)

    # self._write_hist(entry)
    # self._start_dc_presence(entry)


def play_file(path: Path, args: list[str] | None = None) -> subprocess.Popen[bytes]:
    player_command = config_module.config.internal_player_command + [str(path)]
    if args is not None:
        player_command += args

    return open_silent_process(player_command)
