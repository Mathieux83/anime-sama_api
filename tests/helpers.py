"""Shared test doubles and small utilities.

A sleep recorder, MockTransport client/catalogue/season builders, a
fake YoutubeDL, a sync runner, the live-test deselection rule used
by tests/conftest.py, and the doubles shared by the CLI/play/sync
tests: a resolver driven by a reference -> URL-or-exception mapping
(mirroring ``LinkResolver.resolve``, ``isolated()`` included), a
player process, a recording console, and episode/config builders.
"""

import asyncio
import contextlib
import threading
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Self, TypeVar, cast

import httpx
from yt_dlp.utils import DownloadError

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli.config import PlayersConfig
from anime_sama_api.episode import DeferredPlayers, Episode, Languages
from anime_sama_api.langs import Lang, LangId
from anime_sama_api.link_resolver import LinkResolver
from anime_sama_api.season import Season, SeasonLangPage

FAKE_PAYLOAD = b"fake-video-bytes"

T = TypeVar("T")


def run_sync(coro: Coroutine[Any, Any, T]) -> T:
    """Run *coro* to completion from synchronous test code.

    pytest-asyncio may already run an event loop in this thread while
    setting up fixtures for an async test, where asyncio.run() would
    raise; a worker thread always starts with a clean loop state. The
    coroutine's result, or its exception, is propagated to the caller.
    """
    outcome: dict[str, Any] = {}

    def runner() -> None:
        try:
            outcome["value"] = asyncio.run(coro)
        # BaseException on purpose: pytest outcome exceptions derive
        # from it, and everything must reach the caller thread.
        except BaseException as exc:  # noqa: BLE001
            outcome["error"] = exc

    thread = threading.Thread(target=runner)
    thread.start()
    thread.join()
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


def should_deselect_live(markexpr: str, env: Mapping[str, str]) -> bool:
    """Whether collection should drop the live-marked tests.

    Live tests are part of the default local run. Under CI (the CI
    environment variable is present) they are deselected so CI stays
    deterministic and offline, unless an explicit -m expression was
    given, which is always honoured.
    """
    return not markexpr and "CI" in env


def partition_live_items(items: Iterable[Any]) -> tuple[list[Any], list[Any]]:
    """Split collected items into (selected, live-marked) lists."""
    selected: list[Any] = []
    deselected: list[Any] = []
    for item in items:
        if item.get_closest_marker("live") is not None:
            deselected.append(item)
        else:
            selected.append(item)
    return selected, deselected


class NoOpAsyncClient:
    """Async-context-manager stand-in for a resolver's fresh client."""

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False

    async def aclose(self) -> None:
        return None


class FakeResolver:
    """Resolver double driven by a reference -> URL-or-exception mapping.

    Mirrors the ``LinkResolver`` contract the sync bridge relies on:
    ``resolve()`` returns a URL string or raises the mapped exception,
    and ``isolated()`` returns a clone sharing the outcomes and the
    call log, with a no-op client the bridge can close.
    """

    def __init__(self, outcomes: dict[str, str | Exception]) -> None:
        self.outcomes = outcomes
        self.calls: list[str] = []
        self.client = NoOpAsyncClient()

    def isolated(self) -> "FakeResolver":
        clone = FakeResolver(self.outcomes)
        clone.calls = self.calls
        return clone

    async def resolve(self, reference: str) -> str:
        self.calls.append(reference)
        outcome = self.outcomes[reference]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeProcess:
    """Player process double: ``wait()`` reports the chosen exit code."""

    def __init__(self, exit_code: int = 0) -> None:
        self.exit_code = exit_code

    def wait(self) -> int:
        return self.exit_code


class RecordingConsole:
    """Console double recording printed messages and swallowing statuses."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def print(self, *args: object, **_: object) -> None:
        self.messages.append(" ".join(map(str, args)))

    def status(self, *_: object, **__: object) -> contextlib.AbstractContextManager:
        return contextlib.nullcontext()

    def text(self) -> str:
        return "\n".join(self.messages)


def make_episode(
    outcomes: dict[str, str | Exception],
    *,
    name: str = "Episode 1",
    index: int = 1,
    lang_id: LangId = "vostfr",
) -> Episode:
    """Build a deferred episode resolving *outcomes* in one language."""
    resolver = cast(LinkResolver, FakeResolver(outcomes))
    return Episode(
        Languages({lang_id: DeferredPlayers(list(outcomes), resolver)}),
        series_name="Test",
        season_name="Saison 1",
        _name=name,
        index=index,
    )


@dataclass
class FakeConfig:
    """Typed stand-in for the CLI config the play/download paths read."""

    prefer_languages: list[Lang] = field(default_factory=lambda: ["VOSTFR"])
    players_config: PlayersConfig = field(default_factory=PlayersConfig)
    internal_player_command: list[str] = field(default_factory=lambda: ["fake-player"])
    download: bool = False
    url: str = "https://example.test"
    provider_url: str = "https://provider.test"


def make_config(internal_player_command: list[str] | None = None) -> FakeConfig:
    config = FakeConfig()
    if internal_player_command is not None:
        config.internal_player_command = internal_player_command
    return config


def make_sleep_recorder() -> tuple[list[float], Callable[[float], Awaitable[None]]]:
    """Return (delays, sleep): the sleep double records instead of waiting."""
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    return delays, fake_sleep


def make_fake_youtube_dl(
    *, payload: bytes = FAKE_PAYLOAD, failing_urls: Iterable[str] = ()
) -> type[Any]:
    """Fake YoutubeDL at the downloader module seam.

    Records the params it was constructed with, writes ``payload`` to the
    file named by ``outtmpl`` (``%(ext)s`` resolved to ``mp4``, like a real
    yt-dlp run) and returns exit code 0. URLs in ``failing_urls`` raise
    ``DownloadError("Unsupported URL: ...")`` instead, which the downloader
    treats as a non-retryable failure for that player.
    """
    failing = set(failing_urls)

    class FakeYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params
            self.urls: list[str] = []
            FakeYoutubeDL.instances.append(self)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

        def download(self, urls: list[str]) -> int:
            self.urls = list(urls)
            for url in self.urls:
                if url in failing:
                    raise DownloadError(f"Unsupported URL: {url}")
            # Like real yt-dlp: %(ext)s becomes the container and
            # %% unescapes to a literal %.
            target = Path(
                self.params["outtmpl"].removesuffix(".%(ext)s").replace("%%", "%")
                + ".mp4"
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
            for hook in self.params.get("progress_hooks", []):
                hook(
                    {
                        "status": "downloading",
                        "downloaded_bytes": len(payload),
                        "total_bytes": len(payload),
                    }
                )
            return 0

    return FakeYoutubeDL


def recording_client(handler):
    """MockTransport client recording every requested URL, in order."""
    requested: list[str] = []

    def recording(request):
        requested.append(str(request.url))
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(recording))
    return client, requested


def _catalogue(page: str) -> tuple[Catalogue, httpx.AsyncClient]:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=page))
    client = httpx.AsyncClient(transport=transport)
    catalogue = Catalogue("https://example.test/catalogue/one/", client=client)
    return catalogue, client


async def _seasons(page: str):
    transport = httpx.MockTransport(lambda r: httpx.Response(200, text=page))
    async with httpx.AsyncClient(transport=transport) as client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/", name="Alpha", client=client
        )
        return await catalogue.seasons()


async def _names(html: str):
    transport = httpx.MockTransport(lambda r: httpx.Response(404))
    async with httpx.AsyncClient(transport=transport) as client:
        season = Season(
            "https://example.test/catalogue/alpha/saison1/",
            name="saison1",
            series_name="Alpha",
            client=client,
        )
        return season._get_episodes_names(
            SeasonLangPage(lang_id="vostfr", html=html),
            number_of_episodes=2,
            number_of_episodes_max=2,
        )
