import asyncio

from rich import get_console

from ..episode import Episode, iter_resolved_players
from ..link_resolver import RateLimitedError
from . import config as config_module
from . import internal_player

console = get_console()


def _display_name(episode: Episode) -> str:
    return episode.name or episode.short_name


async def play_episode(episode: Episode) -> bool:
    """Play one episode; return True when the player exits with code 0.

    Resolved URLs are tried in order until one plays through. When
    no URL resolves, or every attempt exits non-zero, an English
    message names the episode and the result is False.
    ``PlayerLaunchError`` propagates: a missing player is fatal
    for the whole session, not just this episode.
    """
    resolved_any = False
    last_exit_code: int | None = None
    async for url in iter_resolved_players(
        episode,
        config_module.config.prefer_languages,
        config_module.config.players_config.bans,
        prefer_players=config_module.config.players_config.prefers,
    ):
        resolved_any = True
        command = internal_player.play_url(url)
        last_exit_code = await asyncio.to_thread(command.wait)
        if last_exit_code == 0:
            return True

    if not resolved_any:
        console.print(
            f"No playable URL could be resolved for episode {_display_name(episode)}.",
            style="red",
            markup=False,
        )
    else:
        console.print(
            f"The player exited with code {last_exit_code} while playing "
            f"episode {_display_name(episode)}.",
            style="red",
            markup=False,
        )
    return False


async def async_main(episodes: list[Episode]) -> bool:
    """Play every selected episode in order.

    A failed episode is reported and playback continues with the
    next one. Returns True only when every episode played through;
    otherwise a summary names the failures and the result is False.
    A ``RateLimitedError`` stops playback: a partial summary names
    what played, what failed and what never ran, then the error
    re-raises so the CLI keeps its rate-limit exit code.
    """
    if not episodes:
        return True

    total = len(episodes)
    played: list[Episode] = []
    failed: list[Episode] = []
    for index, episode in enumerate(episodes, start=1):
        console.print(
            f"Playing episode {index}/{total}: {_display_name(episode)}",
            markup=False,
        )
        try:
            ok = await play_episode(episode)
        except RateLimitedError as exc:
            not_played = episodes[index - 1 :]
            console.print(
                f"Rate limit reached: playback stopped ({exc}). "
                f"Partial summary: {len(played)} of {total} episode(s) "
                f"played ({', '.join(map(_display_name, played)) or 'none'}); "
                f"failed: {', '.join(map(_display_name, failed)) or 'none'}; "
                f"not played: {', '.join(map(_display_name, not_played))}.",
                style="red",
                markup=False,
            )
            raise
        (played if ok else failed).append(episode)

    if failed:
        names = ", ".join(_display_name(episode) for episode in failed)
        console.print(
            f"Finished with errors: {len(failed)} of {total} episode(s) "
            f"could not be played: {names}.",
            style="red",
            markup=False,
        )
        return False
    return True
