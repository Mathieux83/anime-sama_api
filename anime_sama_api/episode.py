import asyncio
import itertools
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


def _rewrite_vidmoly_host(url: str) -> str:
    """Rewrite an exact ``vidmoly.to`` hostname to ``vidmoly.net`` only."""
    # Replace only the hostname slice of the authority: userinfo, port,
    # path, query and fragment stay byte for byte, and a vidmoly.to
    # anywhere else (or inside a longer hostname) is left untouched.
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if parts.hostname != "vidmoly.to":
        return url
    authority_start = url.index("//") + 2
    authority_end = authority_start + len(parts.netloc)
    host_start = authority_start
    if "@" in parts.netloc:
        host_start = url.rindex("@", authority_start, authority_end) + 1
    host_end = host_start + len("vidmoly.to")
    if url[host_start:host_end].lower() != "vidmoly.to":
        return url
    return url[:host_start] + "vidmoly.net" + url[host_end:]


def _is_valid_player_url(url: str) -> bool:
    """True only for http(s) player URLs ``validate_url`` accepts."""
    try:
        validate_url(url)
    except (LinkError, ValueError):
        logger.warning("Dropping invalid player URL %r", url)
        return False
    return True


class Players(list[str]):
    """A list of direct player URLs for one language.

    The first two URLs are swapped on construction and an exact
    ``vidmoly.to`` hostname is rewritten to ``vidmoly.net``.
    Entries that are not valid http(s) player URLs (see
    ``validate_url``) are dropped with a warning.
    """

    def __init__(self, players: Iterable[str] = ()) -> None:
        super().__init__(url for url in players if _is_valid_player_url(url))
        self._resolver: LinkResolver | None = None
        self.swap_players()
        for index, url in enumerate(self):
            self[index] = _rewrite_vidmoly_host(url)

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
        """Swap the first two players, when at least two are present."""
        if len(self) < 2:
            return
        self[0], self[1] = (self[1], self[0])

    # Compatibility alias: the pre-rename public name keeps working.
    swapPlayers = swap_players

    def sort_and_filter(
        self, prefer_players: list[str], ban_players: list[str]
    ) -> list[str]:
        """Return the URLs with banned hosts dropped, preferred hosts first."""
        return _sort_and_filter(self, prefer_players, ban_players)


def _sort_and_filter(
    urls: Iterable[str], prefer_players: list[str], ban_players: list[str]
) -> list[str]:
    """Drop banned hostnames, then rank preferred hostnames first.

    Shared by ``Players.sort_and_filter`` (direct URLs) and
    ``DeferredPlayers.sort_and_filter`` (URLs after resolution), so both
    apply the exact same ordering to the URLs they end up with.
    Invalid (non-http(s)) URLs are dropped first, so a ``Players``
    list mutated after construction cannot smuggle one into
    consumption.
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

    valid = [player for player in urls if _is_valid_player_url(player)]
    return sorted([player for player in valid if not ban_filter(player)], key=key)


class Languages(dict[LangId, Players]):
    """Player lists keyed by site language ID (``LangId``).

    Unknown language IDs are dropped at construction, with a warning
    naming the ID. An empty mapping logs a "No player available" warning.
    """

    def __init__(self, *args: dict[LangId, Players], **kargs: Players) -> None:
        super().__init__(*args, **kargs)
        for lang_id in list(self):
            if lang_id not in id2lang:
                logger.warning("Unknown lang_id %r, dropping players", lang_id)
                del self[lang_id]
        if not self:
            logger.warning("No player available for %s", self)

    @property
    def availables(self) -> dict[Lang, list[Players]]:
        """The same player lists regrouped by display language (``Lang``)."""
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
        """Yield URLs by language, then player preference, without duplicates."""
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
    """One episode: its player URLs per language, plus display names.

    ``best()`` returns the first playable URL (or ``None``);
    ``consume_player()`` / ``aconsume_player()`` stream the URLs in
    preference order. Deferred ``lien:`` references are resolved on
    demand (see ``DeferredPlayers``).
    """

    languages: Languages
    series_name: str = ""
    season_name: str = ""
    _name: str = ""
    index: int = 1

    @property
    def name(self) -> str:
        """The episode name, stripped of surrounding whitespace."""
        return self._name.strip()

    @property
    def fancy_name(self) -> str:
        """The name followed by flag emoji for non-VOSTFR languages."""
        return f"{self._name.lstrip()} " + " ".join(
            flags[lang] for lang in self.languages.availables if lang != "VOSTFR"
        )

    @property
    def season_number(self) -> int:
        """The first number in the season name, or 0 when there is none."""
        match_season_number = re.search("\\d+", self.season_name)
        return int(match_season_number.group(0)) if match_season_number else 0

    @property
    def long_name(self) -> str:
        """``season_name - name``."""
        return f"{self.season_name} - {self.name}"

    @property
    def short_name(self) -> str:
        """``Series S01E02``-style compact identifier."""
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

    async def aconsume_player(
        self,
        prefer_languages: list[Lang] | None = None,
        ban_players: list[str] | None = None,
    ) -> AsyncGenerator[str]:
        """Yield resolved player URLs lazily, in preference order.

        Deferred ``lien:`` references are resolved on demand on this
        episode's own client. ``prefer_languages`` defaults to
        ``["VOSTFR"]``; remaining languages follow as fallbacks.
        References that fail to resolve are skipped with a warning,
        ``RateLimitedError`` propagates, and URLs whose hostname is
        in ``ban_players`` are dropped.
        """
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


def candidates_for(
    episode: Episode, prefer_languages: list[Lang]
) -> Generator[tuple[Lang, Players, str]]:
    """Yield ``(language, players, reference)`` candidates in order.

    Languages follow ``ordered_languages(prefer_languages)``; empty
    and duplicate references are dropped, where duplicates are
    keyed by owning resolver (for deferred players) and reference.
    """
    order = ordered_languages(prefer_languages)
    seen: set[tuple[int | None, str]] = set()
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


async def resolve_reference(players: Players, reference: str) -> str:
    """Resolve one candidate reference to a playable URL.

    Deferred players resolve through their ``LinkResolver``; a bare
    ``lien:`` reference without a resolver raises ``LinkError``;
    any other reference is validated as a direct URL.
    """
    if isinstance(players, DeferredPlayers):
        return await players.resolver.resolve(reference)
    if reference.startswith("lien:"):
        raise LinkError("lien: reference without a resolution context")
    return validate_url(reference)


async def iter_resolved_players(
    episode: Episode,
    prefer_languages: list[Lang],
    ban_players: Iterable[str] = (),
    resolve: Callable[[Players, str], Awaitable[str]] | None = None,
    *,
    prefer_players: Iterable[str] = (),
) -> AsyncGenerator[str]:
    """Yield *episode*'s resolved player URLs in preference order.

    Candidates come from ``candidates_for`` and are resolved with
    *resolve* (``resolve_reference`` by default). Failed resolutions
    are skipped with a warning, ``RateLimitedError`` propagates,
    and URLs whose hostname is in ``ban_players`` are dropped.

    Without ``prefer_players`` URLs stream lazily, one resolution at
    a time. With it, every candidate of a language is resolved
    before any of its URLs is yielded, so the resolved URLs can be
    ranked by preferred hostname (``_sort_and_filter``) within that
    language: language order still wins over hostname preference,
    non-preferred hosts keep their resolution order, and the next
    language is only resolved once the previous one is exhausted.
    """
    resolver = resolve or resolve_reference
    bans = set(ban_players)
    prefers = list(prefer_players)
    candidates = list(candidates_for(episode, prefer_languages))

    async def resolve_candidate(
        candidate: tuple[Lang, Players, str],
    ) -> str:
        _language, players, reference = candidate
        return await resolver(players, reference)

    def describe(candidate: tuple[Lang, Players, str]) -> str:
        language, _players, reference = candidate
        return f"{episode.name} / {language}: {reference!r}"

    if not prefers:
        async for url in _iter_resolved_urls(
            candidates, resolve_candidate, describe=describe
        ):
            if urlsplit(url).hostname in bans:
                continue
            yield url
        return

    seen: set[str] = set()
    # groupby only merges *consecutive* equal keys: this relies on
    # candidates_for yielding every candidate of one language
    # contiguously (its outer loop is over languages), so each
    # language forms exactly one group, in preference order.
    for _language, group in itertools.groupby(
        candidates, key=lambda candidate: candidate[0]
    ):
        resolved = [
            url
            async for url in _iter_resolved_urls(
                list(group), resolve_candidate, describe=describe
            )
        ]
        for url in _sort_and_filter(resolved, prefers, list(bans)):
            if url not in seen:
                seen.add(url)
                yield url


def ordered_languages(
    prefer_languages: Iterable[Lang], available: Iterable[Lang] = ()
) -> list[Lang]:
    """Preserve configured priorities, then append fallback languages once."""
    return list(dict.fromkeys([*prefer_languages, *lang2ids, *available]))
