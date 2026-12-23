import asyncio
import itertools
import logging
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import TypeVar
from urllib.parse import urlsplit

from httpx import HTTPError

from .langs import Lang, LangId, flags, id2lang, lang2ids
from .link_resolver import LinkError, LinkResolver, RateLimitedError, validate_url
from .site_http import host_key, safe_url
from .utils import bounded_int

logger = logging.getLogger(__name__)


# Exact vidmoly hostnames the site itself rewrites to vidmoly.biz
# (videos.js replaceVidmoly): vidmoly.net only 301-redirects there
# (live check 23 Dec 2026, 3 embeds), so normalizing straight to
# vidmoly.biz saves the redirect hop and matches the site.
_VIDMOLY_LEGACY_HOSTS = frozenset({"vidmoly.to", "vidmoly.net"})


def _rewrite_vidmoly_host(url: str) -> str:
    """Rewrite an exact legacy vidmoly hostname to ``vidmoly.biz`` only."""
    # Replace only the hostname slice of the authority: userinfo, port,
    # path, query and fragment stay byte for byte, and a vidmoly.to
    # anywhere else (or inside a longer hostname) is left untouched.
    # Case and a trailing DNS root dot still count as the exact host:
    # ``host_key`` normalizes both, like the ban/prefer comparison.
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    key = host_key(url)
    if key not in _VIDMOLY_LEGACY_HOSTS:
        return url
    authority_start = url.index("//") + 2
    authority_end = authority_start + len(parts.netloc)
    host_start = authority_start
    if "@" in parts.netloc:
        host_start = url.rindex("@", authority_start, authority_end) + 1
    host_end = host_start + len(key)
    if url[host_start:host_end].lower() != key:
        return url
    while host_end < authority_end and url[host_end] == ".":
        host_end += 1
    return url[:host_start] + "vidmoly.biz" + url[host_end:]


def _is_valid_player_url(url: str) -> bool:
    """True only for http(s) player URLs ``validate_url`` accepts."""
    try:
        validate_url(url)
    except (LinkError, ValueError):
        logger.warning("Dropping invalid player URL %r", safe_url(url))
        return False
    return True


class Players(list[str]):
    """A list of direct player URLs for one language.

    The first two URLs are swapped on construction and an exact
    ``vidmoly.to``/``vidmoly.net`` hostname is rewritten to
    ``vidmoly.biz``.
    Entries that are not valid http(s) player URLs (see
    ``validate_url``) are dropped with a warning.
    """

    def __init__(self, players: Iterable[str] = ()) -> None:
        super().__init__(url for url in players if _is_valid_player_url(url))
        self.swap_players()
        for index, url in enumerate(self):
            self[index] = _rewrite_vidmoly_host(url)

    @property
    def resolver(self) -> LinkResolver | None:
        """The resolver backing deferred players; direct URLs have none."""
        return None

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


def _configured_host_key(host: str) -> str:
    """Normalize a configured prefer/ban hostname like ``host_key``.

    Entries are bare hostnames, not URLs: the ``//`` prefix lets
    ``host_key`` parse one, so case, a trailing root dot and IDNA
    spelling compare equal to the URL side. An entry with no
    parseable hostname keeps its stripped/lowercased form and simply
    never matches. An exact ``vidmoly.to`` or ``vidmoly.net`` entry
    maps to ``vidmoly.biz``: player URLs are normalized to the
    latter (direct and resolved alike), so naming any of the three
    spellings bans/prefers the same player.
    """
    normalized = host.strip()
    key = host_key(f"//{normalized}") or normalized.lower().rstrip(".")
    return "vidmoly.biz" if key in _VIDMOLY_LEGACY_HOSTS else key


def _sort_and_filter(
    urls: Iterable[str],
    prefer_players: list[str],
    ban_players: list[str],
    *,
    host_infos: dict[str, tuple[str | None, bool]] | None = None,
) -> list[str]:
    """Drop banned hostnames, then rank preferred hostnames first.

    Shared by ``Players.sort_and_filter`` (direct URLs) and
    ``DeferredPlayers.sort_and_filter`` (URLs after resolution), so both
    apply the exact same ordering to the URLs they end up with.
    Invalid (non-http(s)) URLs are dropped first, so a ``Players``
    list mutated after construction cannot smuggle one into
    consumption; an exact legacy vidmoly hostname is normalized to
    ``vidmoly.biz`` here too, so such a list cannot smuggle the
    unnormalized spelling past ban/prefer either.
    """

    def ban_filter(player: str) -> bool:
        return _url_banned(player, ban_players, host_infos)

    def key(player: str) -> int:
        host = host_key(player)
        if host is None:
            return 0
        rank = _entry_rank(prefer_players, host, host_infos)
        return rank - len(prefer_players) if rank < len(prefer_players) else 0

    valid = [
        _rewrite_vidmoly_host(player) for player in urls if _is_valid_player_url(player)
    ]
    return sorted([player for player in valid if not ban_filter(player)], key=key)


# Internal per-reference metadata from the page's ``epsMeta`` /
# ``lecteursInfos`` declarations: (declared host, deleted state or
# None, player name or None, dead host). It only ever filters and
# ranks candidates before resolution; the resolved URL still passes
# validate_url and the ban check, so a lying declaration cannot
# smuggle a URL past either.
_RefMeta = tuple[str, int | None, str | None, bool]
_HostInfos = dict[str, tuple[str | None, bool]]


def _name_key(name: str) -> str:
    """Normalised player name: case-folded, whitespace collapsed.

    ``prefer_players=[" vidmoly "]`` and ``ban_players=["VOE"]``
    therefore match the declared names ``Vidmoly``/``VOE``.
    """
    return " ".join(name.split()).casefold()


def _entry_matches(entry: str, host: str, host_infos: _HostInfos | None) -> bool:
    """True when a configured prefer/ban entry names *host*.

    Additive matching: the exact hostname keeps working (vidmoly
    legacy spellings included), the declared player name matches
    every alias host carrying it, and naming one alias host
    matches the whole name (``voe.sx`` bans every VOE domain,
    ``vidmoly.biz`` prefers ansembed.net).
    """
    if _configured_host_key(entry) == _configured_host_key(host):
        return True
    if not host_infos:
        return False
    name = host_infos.get(_configured_host_key(host), (None, False))[0]
    if name is None:
        return False
    if _name_key(entry) == _name_key(name):
        return True
    entry_name = host_infos.get(_configured_host_key(entry), (None, False))[0]
    return entry_name is not None and _name_key(entry_name) == _name_key(name)


def _entry_rank(entries: list[str], host: str, host_infos: _HostInfos | None) -> int:
    """Index of the first entry matching *host*, else len(entries)."""
    for index, entry in enumerate(entries):
        if _entry_matches(entry, host, host_infos):
            return index
    return len(entries)


def _url_banned(
    url: str, ban_players: list[str], host_infos: _HostInfos | None
) -> bool:
    host = host_key(url)
    return host is not None and _entry_rank(ban_players, host, host_infos) < len(
        ban_players
    )


def _host_infos_of(players: Players) -> _HostInfos | None:
    if isinstance(players, DeferredPlayers):
        return players._host_infos
    return None


def _ref_meta(players: Players, reference: str) -> _RefMeta | None:
    """Declared metadata for *reference*, or None when unknown.

    A direct URL reference knows its own host; a deferred ``lien:``
    reference knows only what ``epsMeta`` declared for it. The
    player name and dead flag come from ``lecteursInfos``.
    """
    host: str | None = None
    state: int | None = None
    if isinstance(players, DeferredPlayers) and players._meta is not None:
        declared = players._meta.get(reference)
        if declared is not None:
            host, state = declared
    if host is None:
        if reference.startswith("lien:"):
            return None
        host = host_key(reference)
        if host is None:
            return None
    name, dead = (None, False)
    infos = _host_infos_of(players)
    if infos:
        name, dead = infos.get(_configured_host_key(host), (None, False))
    return (host, state, name, dead)


def _meta_rank(
    meta: _RefMeta | None,
    prefer_players: list[str],
    host_infos: _HostInfos | None,
) -> int:
    if meta is None:
        return len(prefer_players)
    return _entry_rank(prefer_players, meta[0], host_infos)


def _meta_dropped(
    meta: _RefMeta | None,
    ban_players: list[str],
    host_infos: _HostInfos | None,
) -> bool:
    """True when declared metadata drops the candidate before
    resolution: a deleted state (1/2), a dead host, or a banned
    host/name."""
    if meta is None:
        return False
    return (
        meta[1] is not None
        or meta[3]
        or _entry_rank(ban_players, meta[0], host_infos) < len(ban_players)
    )


class Languages(dict[LangId, Players]):
    """Player lists keyed by site language ID (``LangId``).

    Unknown language IDs are dropped at construction, with a warning
    naming the ID. An empty mapping logs a "No player available"
    warning. Player lists are copied on the way in (construction and
    item assignment), so mutating the caller's ``Players`` afterwards
    does not change this mapping, and the reverse. Assigning an
    unknown language ID raises ``ValueError``.
    """

    def __init__(self, *args: dict[LangId, Players], **kargs: Players) -> None:
        super().__init__(*args, **kargs)
        for lang_id in list(self):
            if lang_id not in id2lang:
                logger.warning("Unknown lang_id %r, dropping players", lang_id)
                del self[lang_id]
            else:
                dict.__setitem__(self, lang_id, _copy_players(self[lang_id]))
        if not self:
            logger.warning("No player available for %s", self)

    def __setitem__(self, lang_id: LangId, players: Players) -> None:
        if lang_id not in id2lang:
            raise ValueError(
                f"Unknown language id {lang_id!r}: expected one of {sorted(id2lang)}."
            )
        dict.__setitem__(self, lang_id, _copy_players(players))

    def _defensive_copy(self) -> "Languages":
        clone = Languages.__new__(Languages)
        dict.__init__(clone, {lang_id: _copy_players(p) for lang_id, p in self.items()})
        return clone

    @property
    def availables(self) -> dict[Lang, list[Players]]:
        """The same player lists regrouped by display language (``Lang``)."""
        availables: dict[Lang, list[Players]] = {}
        for lang_id, players in self.items():
            lang = id2lang.get(lang_id)
            if lang is None:
                # Reachable only by bypassing __setitem__ (e.g.
                # dict.update): a clear error, not a bare KeyError.
                raise ValueError(
                    f"Unknown language id {lang_id!r}: "
                    f"expected one of {sorted(id2lang)}."
                )
            availables.setdefault(lang, []).append(players)
        return availables

    def consume_player(
        self,
        prefer_languages: list[Lang],
        prefer_players: list[str],
        ban_players: list[str],
    ) -> Generator[str]:
        """Yield URLs by language, then player preference, without duplicates.

        With ``prefer_players`` set, every ``LangId`` serving a
        language (``vf``/``vf1``/``vf2`` for VF) is collected
        before ranking, matching ``iter_resolved_players``: a
        preferred host in a later LangId outranks a non-preferred
        host in an earlier one. Without it, URLs stream one
        ``Players`` list at a time, as before.
        """
        available = self.availables
        seen_urls: set[str] = set()
        for language in ordered_languages(prefer_languages, available):
            groups = available.get(language, [])
            streamed = self._consume_declared(
                groups, prefer_players, ban_players, seen_urls
            )
            if streamed is not None:
                yield from streamed
                continue
            if prefer_players:
                # sort_and_filter([], ...) resolves deferred players
                # and drops banned/invalid URLs in LangId order; the
                # regrouped list is then ranked as one language.
                collected = [
                    url
                    for players in groups
                    for url in players.sort_and_filter([], ban_players)
                ]
                urls: Iterable[str] = _sort_and_filter(
                    collected, prefer_players, ban_players
                )
            else:
                urls = (
                    url
                    for players in groups
                    for url in players.sort_and_filter(prefer_players, ban_players)
                )
            for url in urls:
                if url not in seen_urls:
                    seen_urls.add(url)
                    yield url

    @staticmethod
    def _consume_declared(
        groups: list[Players],
        prefer_players: list[str],
        ban_players: list[str],
        seen_urls: set[str],
    ) -> Generator[str] | None:
        """Lazy candidate stream when ``epsMeta`` metadata is present.

        Returns None (historical collect-then-rank path) when no
        group carries metadata, or when ``prefer_players`` is set
        but some candidate's host is undeclared -- ranking those
        honestly requires resolving them first. Otherwise banned
        and deleted candidates are dropped without a request, the
        rest resolve one at a time in preferred order, and the
        resolved URL still faces the ban check.
        """
        if not any(
            isinstance(players, DeferredPlayers) and players._meta is not None
            for players in groups
        ):
            return None
        host_infos: _HostInfos = {}
        for players in groups:
            infos = _host_infos_of(players)
            if infos:
                host_infos.update(infos)
        candidates: list[tuple[Players, str, _RefMeta | None]] = []
        seen_refs: set[tuple[int, str]] = set()
        for players in groups:
            for reference in players:
                key = (id(players), reference)
                if not reference or key in seen_refs:
                    continue
                seen_refs.add(key)
                meta = _ref_meta(players, reference)
                if not _meta_dropped(meta, ban_players, _host_infos_of(players)):
                    candidates.append((players, reference, meta))
        if prefer_players and any(meta is None for _, _, meta in candidates):
            return None
        if prefer_players:
            candidates.sort(
                key=lambda item: _meta_rank(item[2], prefer_players, host_infos)
            )

        def stream() -> Generator[str]:
            for players, reference, _meta in candidates:
                if isinstance(players, DeferredPlayers):
                    resolved = _resolve_references_sync(players, [reference])
                elif _is_valid_player_url(reference):
                    resolved = [_rewrite_vidmoly_host(reference)]
                else:
                    resolved = []
                for url in resolved:
                    if _url_banned(url, ban_players, host_infos) or url in seen_urls:
                        continue
                    seen_urls.add(url)
                    yield url

        return stream()


@dataclass(frozen=True)
class Episode:
    """One episode: its player URLs per language, plus display names.

    ``best()`` returns the first playable URL (or ``None``);
    ``consume_player()`` / ``aconsume_player()`` stream the URLs in
    preference order. Deferred ``lien:`` references are resolved on
    demand (see ``DeferredPlayers``). ``languages`` is copied on
    construction. Equality compares every field; the hash uses only
    the identity fields (series/season/name/index), so it stays
    stable even though the player lists remain mutable.
    """

    languages: Languages = field(hash=False)
    series_name: str = ""
    season_name: str = ""
    _name: str = ""
    index: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(self, "languages", self.languages._defensive_copy())

    @property
    def name(self) -> str:
        """The episode name, stripped of surrounding whitespace."""
        return self._name.strip()

    @property
    def fancy_name(self) -> str:
        """The name followed by flag emoji for non-VOSTFR languages."""
        return (
            f"{self._name.lstrip()} "
            + " ".join(
                flags[lang] for lang in self.languages.availables if lang != "VOSTFR"
            )
        ).rstrip()

    @property
    def season_number(self) -> int:
        """The first number in the season name, or 0 when absent/absurd."""
        match_season_number = re.search("\\d+", self.season_name)
        if match_season_number is None:
            return 0
        return bounded_int(match_season_number.group(0)) or 0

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
        *,
        prefer_players: list[str] | None = None,
    ) -> AsyncGenerator[str]:
        """Yield resolved player URLs lazily, in preference order.

        Deferred ``lien:`` references are resolved on demand on this
        episode's own client. ``prefer_languages`` defaults to
        ``["VOSTFR"]``; remaining languages follow as fallbacks.
        References that fail to resolve are skipped with a warning,
        ``RateLimitedError`` propagates, and URLs whose hostname is
        in ``ban_players`` are dropped. ``prefer_players`` ranks
        preferred hostnames first within each language, like the
        synchronous ``consume_player()``; it is keyword-only so the
        positional ``ban_players`` argument keeps its meaning. With
        ``prefer_players`` set, every candidate of a language is
        resolved before any of its URLs is yielded (see
        ``iter_resolved_players``).
        """
        async for url in iter_resolved_players(
            self,
            ["VOSTFR"] if prefer_languages is None else prefer_languages,
            ban_players or [],
            prefer_players=prefer_players or (),
        ):
            yield url


class DeferredPlayers(Players):
    def __init__(
        self,
        references: Iterable[str],
        resolver: LinkResolver,
        meta: dict[str, tuple[str, int | None]] | None = None,
        host_infos: _HostInfos | None = None,
    ) -> None:
        # Bypass Players.__init__: deferred references are not player URLs,
        # so the swap must not apply to them; the vidmoly rewriting
        # applies to the resolved URLs at the resolution boundary.
        # ``meta`` is the page's internal epsMeta declaration for
        # these references (None when the page declared none).
        list.__init__(self, references)
        self._resolver = resolver
        self._meta = dict(meta) if meta is not None else None
        self._host_infos = dict(host_infos) if host_infos is not None else None

    @property
    def resolver(self) -> LinkResolver:
        return self._resolver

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
        references = [
            reference
            for reference in self
            if not _meta_dropped(
                _ref_meta(self, reference), ban_players, self._host_infos
            )
        ]
        if prefer_players and all(
            _ref_meta(self, reference) is not None for reference in references
        ):
            references.sort(
                key=lambda reference: _meta_rank(
                    _ref_meta(self, reference), prefer_players, self._host_infos
                )
            )
        resolved = _resolve_references_sync(self, references)
        return _sort_and_filter(
            resolved, prefer_players, ban_players, host_infos=self._host_infos
        )


def _copy_players(players: Players) -> Players:
    # Order-preserving copy: Players(...) would re-swap the first two
    # URLs and DeferredPlayers must keep its resolver (shared cache).
    if isinstance(players, DeferredPlayers):
        return DeferredPlayers(
            list(players), players.resolver, players._meta, players._host_infos
        )
    clone = Players()
    list.extend(clone, players)
    return clone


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
    dropped, preserving resolution order. An exact legacy vidmoly
    hostname is normalized to ``vidmoly.biz`` at this resolution
    boundary (sync bridge and async alike, like direct ``Players``),
    before deduplication and before any ban/prefer check downstream.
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
        if not url:
            continue
        url = _rewrite_vidmoly_host(url)
        if url in seen:
            continue
        seen.add(url)
        yield url


async def _collect_resolved_urls(
    players: DeferredPlayers, references: list[str] | None = None
) -> list[str]:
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
                list(players) if references is None else references,
                isolated.resolve,
                describe=lambda reference: f"{safe_url(reference)!r}",
            )
        ]


def _resolve_references_sync(
    players: DeferredPlayers, references: list[str] | None = None
) -> list[str]:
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
        return asyncio.run(_collect_resolved_urls(players, references))

    def worker() -> list[str]:
        return asyncio.run(_collect_resolved_urls(players, references))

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
            lang = id2lang.get(lang_id)
            if lang is None:
                raise ValueError(
                    f"Unknown language id {lang_id!r}: "
                    f"expected one of {sorted(id2lang)}."
                )
            if lang != language:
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
    bans = list(ban_players)
    prefers = list(prefer_players)
    # Declared-deleted and declared-banned candidates drop out
    # before any resolution; undeclared ones resolve as before.
    candidates = [
        candidate
        for candidate in candidates_for(episode, prefer_languages)
        if not _meta_dropped(
            _ref_meta(candidate[1], candidate[2]),
            bans,
            _host_infos_of(candidate[1]),
        )
    ]
    host_infos: _HostInfos = {}
    for _language, players, _reference in candidates:
        infos = _host_infos_of(players)
        if infos:
            host_infos.update(infos)

    async def resolve_candidate(
        candidate: tuple[Lang, Players, str],
    ) -> str:
        _language, players, reference = candidate
        return await resolver(players, reference)

    def describe(candidate: tuple[Lang, Players, str]) -> str:
        language, _players, reference = candidate
        return f"{episode.name} / {language}: {safe_url(reference)!r}"

    if not prefers or all(
        _ref_meta(players, reference) is not None
        for _language, players, reference in candidates
    ):
        # Every host is declared (or no ranking is asked for):
        # order candidates first, then resolve lazily in that
        # order -- the first URL costs one resolution, and a
        # failed preferred candidate falls back to the next.
        # Language order still wins over hostname preference.
        if prefers:
            candidates = sorted(
                candidates,
                key=lambda candidate: (
                    ordered_languages(prefer_languages).index(candidate[0]),
                    _meta_rank(
                        _ref_meta(candidate[1], candidate[2]), prefers, host_infos
                    ),
                ),
            )
        async for url in _iter_resolved_urls(
            candidates, resolve_candidate, describe=describe
        ):
            if _url_banned(url, bans, host_infos):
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
        for url in _sort_and_filter(resolved, prefers, bans, host_infos=host_infos):
            if url not in seen:
                seen.add(url)
                yield url


def ordered_languages(
    prefer_languages: Iterable[Lang], available: Iterable[Lang] = ()
) -> list[Lang]:
    """Preserve configured priorities, then append fallback languages once."""
    return list(dict.fromkeys([*prefer_languages, *lang2ids, *available]))
