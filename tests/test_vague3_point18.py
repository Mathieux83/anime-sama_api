"""Vague 3 point 18: global state and leaky seams.

Download progress lives in a per-call session object (no module
globals, no config-singleton read at import or session build), the
search/search_iter pair shares one core, package imports are
relative, ``cli`` is a regular package, and ``LazyEpisode`` /
``DeferredPlayers`` need no cast or asserting property.
"""

import asyncio
import inspect
import subprocess
import sys
import threading
from collections.abc import Generator
from pathlib import Path

import httpx

import anime_sama_api.cli as cli_package
import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli.downloader import LazyEpisode
from anime_sama_api.episode import DeferredPlayers, Episode, Languages, Players
from anime_sama_api.link_resolver import LinkResolver
from anime_sama_api.top_level import AnimeSama

PACKAGE = Path(downloader_module.__file__).parents[1]


def test_no_module_level_progress_state():
    for name in (
        "download_progress",
        "total_progress",
        "progress",
        "_progress_ready",
        "_ensure_progress",
    ):
        assert name not in vars(downloader_module), name


def test_download_session_is_per_call_and_config_driven():
    session_type = downloader_module._DownloadSession
    plain = session_type(show_players=False)
    with_players = session_type(show_players=True)
    assert plain.downloads is not with_players.downloads
    assert plain.total is not with_players.total
    # show_players adds exactly the site column.
    assert len(with_players.downloads.columns) == len(plain.downloads.columns) + 1
    plain.downloads.add_task("x", episode_name="E", site="")
    assert with_players.downloads.tasks == []


def test_importing_downloader_reads_no_config_singleton():
    code = (
        "import sys; import anime_sama_api.cli.downloader; "
        "m = sys.modules['anime_sama_api.cli.config']; "
        "assert 'config' not in vars(m), 'config singleton loaded at import'"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_cli_is_a_regular_package():
    assert cli_package.__file__ is not None
    assert Path(cli_package.__file__).name == "__init__.py"


def test_package_imports_are_relative():
    offenders = []
    for path in PACKAGE.rglob("*.py"):
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            stripped = line.strip()
            if stripped.startswith(("from anime_sama_api", "import anime_sama_api")):
                offenders.append(f"{path.name}:{number}: {stripped}")
    assert offenders == []


def test_lazy_episode_delegates_without_cast():
    episode = Episode(
        Languages(vostfr=Players(["https://player.example/v"])),
        series_name="Series",
        season_name="Saison 1",
        _name="Episode 1",
    )

    async def resolve(players, reference):
        return reference

    lazy = LazyEpisode(episode, asyncio.new_event_loop(), resolve, threading.Event())
    assert lazy.name == episode.name
    assert lazy.series_name == episode.series_name
    assert lazy.season_name == episode.season_name
    assert lazy.languages is episode.languages
    source = Path(downloader_module.__file__).read_text(encoding="utf-8")
    assert "cast(list[Episode]" not in source
    assert "__getattr__" not in source


def test_players_resolver_is_read_only_without_assert():
    assert Players(["https://example.com/a"]).resolver is None
    for owner in (Players, DeferredPlayers):
        prop = inspect.getattr_static(owner, "resolver")
        assert isinstance(prop, property) and prop.fset is None
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    )
    resolver = LinkResolver(client, "https://example.test/catalogue/x/saison1/vostfr/")
    try:
        deferred = DeferredPlayers(["lien:x"], resolver)
        assert deferred.resolver is resolver
    finally:
        asyncio.run(client.aclose())


def _fake_anime_sama(pages: int, fetched: list[int]) -> AnimeSama:
    class FakeAnimeSama(AnimeSama):
        async def _fetch_search_page(
            self, query: str, page: int | None = None
        ) -> httpx.Response:
            assert page is None
            fetched.append(1)
            return httpx.Response(200, text="page-1")

        async def _fetch_later_search_page(
            self, query: str, page: int
        ) -> httpx.Response:
            fetched.append(page)
            return httpx.Response(200, text=f"page-{page}")

        @staticmethod
        def _last_search_page(html: str) -> int:
            return pages

        def _yield_catalogues_from(self, html: str) -> Generator[Catalogue]:
            yield Catalogue(
                f"https://example.test/catalogue/{html}/",
                name=html,
                client=self.client,
            )

    return FakeAnimeSama("https://example.test/")


def test_search_and_search_iter_share_one_core():
    assert hasattr(AnimeSama, "_search_catalogues")
    fetched: list[int] = []
    anime = _fake_anime_sama(3, fetched)
    try:
        names = [catalogue.name for catalogue in asyncio.run(anime.search("q"))]
        assert names == ["page-1", "page-2", "page-3"]
        assert fetched == [1, 2, 3]

        fetched.clear()

        async def collect_first_then_rest():
            stream = anime.search_iter("q")
            first = await anext(stream)
            # Streaming: later pages are not fetched before consumption.
            assert fetched == [1]
            return [first, *[item async for item in stream]]

        names = [catalogue.name for catalogue in asyncio.run(collect_first_then_rest())]
        assert names == ["page-1", "page-2", "page-3"]
        assert fetched == [1, 2, 3]
    finally:
        asyncio.run(anime.aclose())
