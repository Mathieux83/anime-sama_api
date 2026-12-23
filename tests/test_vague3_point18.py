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
from pathlib import Path
from types import SimpleNamespace

import anime_sama_api.cli as cli_package
import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.cli.downloader import LazyEpisode
from anime_sama_api.episode import DeferredPlayers, Episode, Languages, Players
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
    resolver = SimpleNamespace()
    deferred = DeferredPlayers(["lien:x"], resolver)  # type: ignore[arg-type]
    assert deferred.resolver is resolver


def _fake_anime_sama(pages, fetched):
    anime = object.__new__(AnimeSama)

    async def fetch_first(query):
        fetched.append(1)
        return SimpleNamespace(text="page-1")

    async def fetch_later(query, page):
        fetched.append(page)
        return SimpleNamespace(text=f"page-{page}")

    anime._fetch_search_page = fetch_first
    anime._fetch_later_search_page = fetch_later
    anime._last_search_page = staticmethod(lambda html: pages)
    anime._yield_catalogues_from = lambda html: [html]
    return anime


def test_search_and_search_iter_share_one_core():
    assert hasattr(AnimeSama, "_search_catalogues")
    fetched = []
    anime = _fake_anime_sama(3, fetched)
    assert asyncio.run(anime.search("q")) == ["page-1", "page-2", "page-3"]
    assert fetched == [1, 2, 3]

    fetched.clear()

    async def collect_first_then_rest():
        stream = anime.search_iter("q")
        first = await anext(stream)
        # Streaming: later pages are not fetched before consumption.
        assert fetched == [1]
        return [first, *[item async for item in stream]]

    assert asyncio.run(collect_first_then_rest()) == ["page-1", "page-2", "page-3"]
    assert fetched == [1, 2, 3]
