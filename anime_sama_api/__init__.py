from collections.abc import Callable
from typing import NoReturn, cast

from .catalogue import Catalogue
from .cli.config import ConfigError
from .episode import Episode, Languages, Players
from .langs import Lang, LangId, flags, id2lang, lang2ids
from .link_resolver import LinkError, RateLimitedError
from .season import EpisodeDataUnavailableError, Season
from .site_http import SiteRequestError
from .top_level import AnimeSama, EpisodeRelease, find_site_url


class CliExtraMissingError(ImportError):
    """A CLI-only entry point was used without the [cli] extra installed."""


def _cli_unavailable(*args: object, **kwargs: object) -> NoReturn:
    raise CliExtraMissingError(
        "This anime-sama_api function could not run because the required "
        "dependencies were not installed.\nMake sure you've installed "
        "everything with: pip install 'anime-sama-cli-api[cli]'"
    )


try:
    from .cli.downloader import download, multi_download
except ModuleNotFoundError as exc:
    # Only the [cli] extra being absent (rich / yt_dlp) may install
    # the stubs below; any other import failure is a bug and must
    # surface as-is instead of being masked as a missing extra.
    if (exc.name or "").partition(".")[0] not in {"rich", "yt_dlp"}:
        raise

    def main(argv: list[str] | None = None) -> int:
        """Report the missing [cli] extra and return exit code 1."""
        try:
            _cli_unavailable()
        except CliExtraMissingError as exc:
            print(exc)
            return 1

    # Fallback stubs for the CLI-only entry points: the real signatures
    # live in cli.downloader; these raise CliExtraMissingError, which
    # main() above reports before returning exit code 1.
    download = cast(Callable[..., bool], _cli_unavailable)
    multi_download = cast(Callable[..., list[bool]], _cli_unavailable)
else:

    def main(argv: list[str] | None = None) -> int:
        """Run the anime-sama CLI and return its exit code."""
        from .cli.__main__ import main as cli_main

        return cli_main(argv)


__all__ = [
    "AnimeSama",
    "Catalogue",
    "CliExtraMissingError",
    "ConfigError",
    "Episode",
    "EpisodeDataUnavailableError",
    "EpisodeRelease",
    "Lang",
    "LangId",
    "Languages",
    "LinkError",
    "Players",
    "RateLimitedError",
    "Season",
    "SiteRequestError",
    "download",
    "find_site_url",
    "flags",
    "id2lang",
    "lang2ids",
    "main",
    "multi_download",
]
