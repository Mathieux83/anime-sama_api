from collections.abc import Callable
from typing import NoReturn, cast

from .catalogue import Catalogue
from .episode import Episode, Languages, Players
from .langs import Lang, LangId, flags, id2lang, lang2ids
from .season import Season
from .site_http import SiteRequestError
from .top_level import AnimeSama, find_site_url

try:
    from .cli.downloader import download, multi_download
except ImportError:
    import sys

    def _cli_unavailable(*args: object, **kwargs: object) -> NoReturn:
        print(
            "This anime-sama_api function could not run because the required "
            "dependencies were not installed.\nMake sure you've installed "
            "everything with: pip install 'anime-sama-cli-api[cli]'"
        )

        sys.exit(1)

    def main(argv: list[str] | None = None) -> int:
        _cli_unavailable()

    # Fallback stubs for the CLI-only entry points: the real signatures
    # live in cli.downloader, these only print the install hint and exit.
    download = cast(Callable[..., bool], _cli_unavailable)
    multi_download = cast(Callable[..., list[bool]], _cli_unavailable)
else:

    def main(argv: list[str] | None = None) -> int:
        from .cli.__main__ import main as cli_main

        return cli_main(argv)


__all__ = [
    "AnimeSama",
    "Catalogue",
    "Episode",
    "Lang",
    "LangId",
    "Languages",
    "Players",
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
