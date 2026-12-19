import asyncio
import logging
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TypeVar
from urllib.parse import urlparse, urlsplit

from httpx import HTTPError

from .langs import Lang, LangId, flags, id2lang, lang2ids
from .link_resolver import LinkError, LinkResolver, RateLimitedError, validate_url

logger = logging.getLogger(__name__)


class Players(list[str]):
    def __init__(self, players: Iterable[str] = ()) -> None:
        super().__init__(players)
        self._resolver: LinkResolver | None = None
        self.swap_players()
        for index, _ in enumerate(self):
            self[index] = self[index].replace("vidmoly.to", "vidmoly.net")

    @property
    def resolver(self) -> LinkResolver | None:
        """The link resolver backing deferred players, if any.

        Plain ``Players`` hold direct URLs and return ``None``;
        :class:`DeferredPlayers` always carries a resolver.
        """
        return self._resolver

    @resolver.setter
    def resolver(self, resolver: LinkResolver) -> None:
        self._resolver = resolver

    def swap_players(self) -> None:
        if len(self) < 2:
            return
        self[0], self[1] = (self[1], self[0])

    # Compatibility alias: the pre-rename public name keeps working.
    swapPlayers = swap_players

    def sort_and_filter(
        self, prefer_players: list[str], ban_players: list[str]
    ) -> list[str]:
        return _sort_and_filter(self, prefer_players, ban_players)


def _sort_and_filter(
    urls: Iterable[str], prefer_players: list[str], ban_players: list[str]
) -> list[str]:
    """Drop banned hostnames, then rank preferred hostnames first.

    Shared by ``Players.sort_and_filter`` (direct URLs) and
    ``DeferredPlayers.sort_and_filter`` (URLs after resolution), so both
    apply the exact same ordering to the URLs they end up with.
    """

    def ban_filter(player: str) -> bool:
        player_hostname = urlparse(player).hostname
        if player_hostname is None:
            return False
        return player_hostname in ban_players

    def key(player: str) -> int:
        player_hostname = urlparse(player).hostname
        if player_hostname is None:
            return 0
        try:
            return prefer_players.index(player_hostname) - len(prefer_players)
        except ValueError:
            return 0

    return sorted([player for player in urls if not ban_filter(player)], key=key)


class Languages(dict[LangId, Players]):
    def __init__(self, *args: dict[LangId, Players], **kargs: Players) -> None:
        super().__init__(*args, **kargs)
        if not self:
            logger.warning("No player available for %s", self)

    @property
    def availables(self) -> dict[Lang, list[Players]]:
        availables: dict[Lang, list[Players]] = {}
        for lang_id, players in self.items():
            if availables.get(id2lang[lang_id]) is None:
                availables[id2lang[lang_id]] = []
            availables[id2lang[lang_id]].append(players)
        return availables

    def consume_player(
        self,
        prefer_languages: list[Lang],
        prefer_players: list[str],
        ban_players: list[str],
    ) -> Generator[str]:
        available = self.availables
        seen_urls: set[str] = set()
        for language in ordered_languages(prefer_languages, available):
            for players in available.get(language, []):
                for url in players.sort_and_filter(prefer_players, ban_players):
                    if url not in seen_urls:
                        seen_urls.add(url)
                        yield url


@dataclass(frozen=True)
class Episode:
    languages: Languages
    series_name: str = ""
    season_name: str = ""
    _name: str = ""
    index: int = 1

    @property
    def name(self) -> str:
        return self._name.strip()

    @property
    def fancy_name(self) -> str:
        return f"{self._name.lstrip()} " + " ".join(
            flags[lang] for lang in self.languages.availables if lang != "VOSTFR"
        )

    @property
    def season_number(self) -> int:
        match_season_number = re.search("\\d+", self.season_name)
        return int(match_season_number.group(0)) if match_season_number else 0

    @property
    def long_name(self) -> str:
        return f"{self.season_name} - {self.name}"

    @property
    def short_name(self) -> str:
        return f"{self.series_name} S{self.season_number:02}E{self.index:02}"

    def __str__(self) -> str:
        return self.fancy_name

    def consume_player(
        self,
        prefer_languages: list[Lang],
        prefer_players: list[str] | None = None,
        ban_players: list[str] | None = None,
    ) -> Generator[str]:
        """Yield player URLs in preference order.

        Episodes backed by deferred players resolve their references
        synchronously, which performs network I/O and blocks until each
        language's references are resolved. The synchronous bridge
        resolves through a fresh HTTP client (see
        :meth:`LinkResolver.isolated`), so a transport or headers
        injected into the episode's client are not carried over. In
        asynchronous code, prefer ``aconsume_player()`` so resolution
        stays lazy, non-blocking, and on the episode's own client.
        """
        if prefer_players is None:
            prefer_players = []
        if ban_players is None:
            ban_players = []
        yield from self.languages.consume_player(
            prefer_languages, prefer_players, ban_players
        )

    def best(self, prefer_languages: list[Lang]) -> str | None:
        """Return the first player URL, or ``None`` if none resolves.

        For deferred episodes this resolves references synchronously
        (network I/O) through a fresh HTTP client; in asynchronous
        code, prefer ``aconsume_player()``.
        """
        try:
            return next(self.consume_player(prefer_languages))
        except StopIteration:
            return None

    async def aconsume_player(self, prefer_languages=None, ban_players=None):
        """Yield resolved URLs on demand, suitable for the current HTML/API backend."""
        async for url in iter_resolved_players(
            self,
            ["VOSTFR"] if prefer_languages is None else prefer_languages,
            ban_players or [],
        ):
            yield url


class DeferredPlayers(Players):
    def __init__(self, references: Iterable[str], resolver: LinkResolver) -> None:
        # Bypass Players.__init__: deferred references are not player URLs,
        # so the swap/vidmoly rewriting must not apply to them.
        list.__init__(self, references)
        self.resolver = resolver

    @property
    def resolver(self) -> LinkResolver:  # type: ignore[override]
        # DeferredPlayers always carries the resolver set in __init__.
        assert self._resolver is not None
        return self._resolver

    @resolver.setter
    def resolver(self, resolver: LinkResolver) -> None:
        self._resolver = resolver

    def sort_and_filter(
        self, prefer_players: list[str], ban_players: list[str]
    ) -> list[str]:
        """Resolve the deferred references, then sort/filter the URLs.

        Resolving references performs network I/O, so this synchronous
        call blocks until every reference has been resolved or
        skipped. The bridge resolves through an isolated resolver
        with a fresh HTTP client, closed in the bridge's own loop:
        the episode's client and its connection pool are never used
        from another loop, and a transport or headers injected into
        that client are not carried over. In asynchronous code,
        prefer ``Episode.aconsume_player()``, which resolves lazily
        on the episode's own client without blocking the event loop.

        References whose resolution fails with ``LinkError`` or
        ``HTTPError`` are skipped with a warning, mirroring
        ``iter_resolved_players``; ``RateLimitedError`` propagates.
        Duplicate URLs are dropped, preserving resolution order, before
        ``_sort_and_filter`` runs on the resolved URLs.
        """
        resolved = _resolve_references_sync(self)
        return _sort_and_filter(resolved, prefer_players, ban_players)


_Candidate = TypeVar("_Candidate")


async def _iter_resolved_urls(
    candidates: Iterable[_Candidate],
    resolve: Callable[[_Candidate], Awaitable[str]],
    *,
    describe: Callable[[_Candidate], str],
) -> AsyncGenerator[str]:
    """Yield resolved URLs for *candidates*, skipping failures.

    The single resolve/skip policy shared by the synchronous bridge
    (``_collect_resolved_urls``) and ``iter_resolved_players``:
    ``LinkError``/``HTTPError`` failures are skipped with an English
    warning naming the candidate through *describe*,
    ``RateLimitedError`` propagates, and falsy or duplicate URLs are
    dropped, preserving resolution order.
    """
    seen: set[str] = set()
    for candidate in candidates:
        try:
            url = await resolve(candidate)
        except RateLimitedError:
            raise
        except (LinkError, HTTPError) as exc:
            logger.warning(
                "%s: resolution failed (%s), skipping",
                describe(candidate),
                type(exc).__name__,
            )
            continue
        if not url or url in seen:
            continue
        seen.add(url)
        yield url


async def _collect_resolved_urls(players: DeferredPlayers) -> list[str]:
    """Collect *players*' resolved URLs through an isolated resolver.

    The isolated resolver's fresh client is created and closed inside
    this coroutine's loop, so the bridge never touches the original
    resolver's client or lock from a foreign loop.
    """
    isolated = players.resolver.isolated()
    async with isolated.client:
        return [
            url
            async for url in _iter_resolved_urls(
                list(players), isolated.resolve, describe=repr
            )
        ]


def _resolve_references_sync(players: DeferredPlayers) -> list[str]:
    """Run deferred resolution to completion from synchronous code.

    Resolution always goes through an isolated resolver with a fresh
    HTTP client (see ``_collect_resolved_urls``), closed in the
    bridge's loop; the original client is never reused cross-loop.
    Without a running event loop in the current thread, a single
    ``asyncio.run`` collects the resolved URLs. When a loop is already
    running in this thread (synchronous API called from a coroutine),
    ``asyncio.run`` executes in a worker thread instead, and its result
    or exception is propagated back to the caller.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_collect_resolved_urls(players))

    def worker() -> list[str]:
        return asyncio.run(_collect_resolved_urls(players))

    with ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="deferred-players-resolver"
    ) as pool:
        # Future.result() re-raises whatever the worker raised.
        return pool.submit(worker).result()


def candidates_for(episode, prefer_languages):
    order = ordered_languages(prefer_languages)
    seen = set()
    for language in order:
        for lang_id, players in episode.languages.items():
            if id2lang[lang_id] != language:
                continue
            for ref in players:
                owner = (
                    id(players.resolver)
                    if isinstance(players, DeferredPlayers)
                    else None
                )
                key = (owner, ref)
                if ref and key not in seen:
                    seen.add(key)
                    yield (language, players, ref)


async def resolve_reference(players, reference):
    if isinstance(players, DeferredPlayers):
        return await players.resolver.resolve(reference)
    if reference.startswith("lien:"):
        raise LinkError("Référence sans contexte de résolution")
    return validate_url(reference)


async def iter_resolved_players(
    episode, prefer_languages, ban_players=(), resolve=None
):
    resolver = resolve or resolve_reference
    bans = set(ban_players)
    candidates = list(candidates_for(episode, prefer_languages))

    async def resolve_candidate(
        candidate: tuple[Lang, Players, str],
    ) -> str:
        _language, players, reference = candidate
        return await resolver(players, reference)

    def describe(candidate: tuple[Lang, Players, str]) -> str:
        language, _players, reference = candidate
        return f"{episode.name} / {language}: {reference!r}"

    async for url in _iter_resolved_urls(
        candidates, resolve_candidate, describe=describe
    ):
        if urlsplit(url).hostname in bans:
            continue
        yield url


def ordered_languages(prefer_languages, available=()):
    """Preserve configured priorities, then append fallback languages once."""
    return list(dict.fromkeys([*prefer_languages, *lang2ids, *available]))
