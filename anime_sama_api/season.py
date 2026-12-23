import asyncio
import logging
import re
from ast import literal_eval
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from functools import reduce
from typing import cast, get_args
from urllib.parse import SplitResult, unquote

from httpx import AsyncClient, Response

from .episode import DeferredPlayers, Episode, Languages, Players
from .langs import LangId, flagid2lang, lang2ids
from .link_resolver import (
    LinkError,
    LinkResolver,
    PageData,
    RateLimitedError,
    bounded_field,
    page_js_views,
    parse_page,
)
from .site_http import (
    OwnedClientMixin,
    error_for_response,
    get_without_downgrade,
    is_redirect_status,
    make_internal_client,
    safe_netloc,
    safe_url,
)
from .utils import canonical_host, parse_http_url, remove_some_js_comments

logger = logging.getLogger(__name__)

# Same bound as the AnimeSama.search page fetches: parallel enough to
# hide latency, low enough to avoid inviting HTTP 429s.
_LANGUAGE_PAGE_CONCURRENCY = 5

_Rows = dict[LangId, list[DeferredPlayers]]

_SRC_ATTR_RE = re.compile(r'src="', re.IGNORECASE)
_FLAG_PREFIX_RE = re.compile(r"flag_", re.IGNORECASE)
_SPAN_OPEN_RE = re.compile(r"<span", re.IGNORECASE)
_VOSTFR_SPAN_TAIL_RE = re.compile(r">\s*VOSTFR\s*</span>", re.IGNORECASE)


def _vostfr_flag(page: str) -> str:
    """Flag id of the first flag image before a VOSTFR label, or "".

    Linear replacement for the ``src="[^"]*flag_(.+?)\\.png".*?
    <span[^>]*>\\s*VOSTFR\\s*</span>`` regex (quadratic on a
    trapped page, audit tour 4 point 2), with the same match:
    the first ``src="...flag_<id>.png"`` value (last ``flag_``
    in it, as the greedy ``[^"]*`` chose), then a VOSTFR span
    after it. Without such a span after that first candidate a
    later candidate cannot match either. Candidate values end
    at their closing quote and never overlap the next candidate,
    and span opens/tails merge in one forward pass.
    """
    flag = ""
    candidate_end = -1
    for src in _SRC_ATTR_RE.finditer(page):
        quote = page.find('"', src.end())
        if quote == -1:
            break
        value = page[src.end() : quote]
        if value[-4:].lower() != ".png":
            continue
        png_start = len(value) - 4
        flag = ""
        for prefix in _FLAG_PREFIX_RE.finditer(value):
            if prefix.end() < png_start:
                flag = value[prefix.end() : png_start]
        if flag:
            candidate_end = quote + 1
            break
    if candidate_end == -1:
        return ""
    opens = _SPAN_OPEN_RE.finditer(page, candidate_end)
    next_open = next(opens, None)
    last_open = -1
    for tail in _VOSTFR_SPAN_TAIL_RE.finditer(page, candidate_end):
        while next_open is not None and next_open.start() < tail.start():
            last_open = next_open.start()
            next_open = next(opens, None)
        if last_open != -1 and page.rfind(">", last_open, tail.start()) == -1:
            return flag.lower()
    return ""


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _canonical_origin(parts: SplitResult | None) -> tuple[str, str, int] | None:
    # The one origin spelling identity, votes and adoption compare:
    # scheme, canonical_host (case, a trailing DNS root dot and IDNA
    # spelling folded, invalid hosts rejected) and the effective
    # port, so an explicit default port is the same origin as none
    # and a non-default port stays part of the origin.
    if parts is None or parts.scheme not in _DEFAULT_PORTS:
        return None
    host = canonical_host(parts.hostname)
    if host is None:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    return parts.scheme, host, _DEFAULT_PORTS[parts.scheme] if port is None else port


def _origin_netloc(origin: tuple[str, str, int]) -> str:
    scheme, host, port = origin
    return safe_netloc(host, None if port == _DEFAULT_PORTS[scheme] else port)


def validated_page_url(url: str, owner: str) -> tuple[str, str, list[str]]:
    # Validate a catalogue/season page URL on top of the shared
    # parse_http_url rules (absolute http(s), host, no userinfo, no
    # whitespace/control/backslash, no dot segments, bracketed IPv6
    # only, valid port). Construction used to index/split the raw
    # string, so "" or a short relative path crashed with a bare
    # IndexError and a host-only URL silently used the host as the
    # page name. A page URL additionally needs a non-empty path,
    # without query or fragment (page identity must not carry
    # tracking parameters); anything else raises a clear ValueError
    # before any client is created. The origin is canonicalised
    # (see _canonical_origin) so equivalent spellings -- host case,
    # a trailing root dot, an explicit default port -- are one URL
    # for identity, votes and adoption alike; the path is kept as
    # written. Returns (url with trailing slash, site_url,
    # segments).
    error = ValueError(
        f"Invalid {owner} URL {safe_url(url)!r}: expected an "
        "absolute http(s) URL with a host and a non-empty page "
        "path, without userinfo, dot segments, query or fragment, "
        "e.g. 'https://example.test/catalogue/<series>/'.",
    )
    parts = parse_http_url(url)
    segments = (
        [unquote(segment) for segment in parts.path.split("/") if segment]
        if parts is not None
        else []
    )
    origin = _canonical_origin(parts)
    if parts is None or origin is None or not segments or parts.query or parts.fragment:
        raise error
    path = parts.path if parts.path.endswith("/") else parts.path + "/"
    site_url = f"{origin[0]}://{_origin_netloc(origin)}/"
    return f"{origin[0]}://{_origin_netloc(origin)}{path}", site_url, segments


def adopted_page_url(
    base_url: str,
    candidates: list[str],
    owner: str,
    *,
    path_change_votes: int | None,
) -> tuple[str, str] | None:
    """Page URL to adopt from redirect *candidates*, or None.

    The shared Catalogue/Season adoption contract, on canonical
    origins (see ``validated_page_url``): candidates equal to
    *base_url* are not moves, however spelled, and votes spelled
    equivalently agree instead of cancelling each other out.
    Nothing is adopted when the moved candidates disagree, or when
    any candidate is not a valid page URL. A pure origin change
    (canonical scheme/host/port moved, path identical) -- the
    legitimate domain migration -- is adopted from a single vote.
    A path change (another series/season) is adopted only with at
    least *path_change_votes* concordant votes (Season: two
    languages); ``None`` never adopts a path change (Catalogue:
    one redirect is a single vote). Returns ``(url, site_url)``.
    """
    try:
        base, _site_url, _segments = validated_page_url(base_url, owner)
        normalized = [validated_page_url(candidate, owner) for candidate in candidates]
    except ValueError:
        return None
    moved = [entry for entry in normalized if entry[0] != base]
    if not moved or len({entry[0] for entry in moved}) != 1:
        return None
    candidate, site_url, _segments = moved[0]
    base_parts = parse_http_url(base)
    target_parts = parse_http_url(candidate)
    if base_parts is None or target_parts is None:  # both validated above
        return None
    same_path = [s for s in base_parts.path.split("/") if s] == [
        s for s in target_parts.path.split("/") if s
    ]
    origin_changed = _canonical_origin(target_parts) != _canonical_origin(base_parts)
    if (path_change_votes is not None and len(moved) >= path_change_votes) or (
        origin_changed and same_path
    ):
        return candidate, site_url
    return None


class EpisodeDataUnavailableError(RuntimeError):
    """Raised when a season's episode data cannot be retrieved or parsed."""


@dataclass
class SeasonLangPage:
    lang_id: LangId
    html: str = ""


_LoadedPages = tuple[list[SeasonLangPage], _Rows]


class Season(OwnedClientMixin):
    """One season of a catalogue, identified by its page URL.

    ``episodes()`` fetches every language page and merges them into
    episodes with deferred player references. Construction raises
    ``ValueError`` when *url* is not an absolute http(s) page URL
    with a host and a non-empty path, without userinfo, whitespace,
    dot segments, query or fragment (see ``parse_http_url``).
    Equivalent origin spellings (host case, a trailing DNS root
    dot, an explicit default port) canonicalise to one URL.
    Identity (``__eq__``/``__hash__``) is the construction URL and
    never moves; adoption may move ``url`` only under the
    ``_adopt_batch_url`` contract (a pure origin change, or a path
    change two languages agree on).
    """

    def __init__(
        self,
        url: str,
        name: str = "",
        series_name: str = "",
        client: AsyncClient | None = None,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.url, self.site_url, segments = validated_page_url(url, "Season")
        # Immutable identity for __eq__/__hash__: ``url`` may later
        # move on adoption, and a hash that moves with it would
        # corrupt any set/dict holding this season (revue 5 point
        # 5, mirroring Catalogue tour 5 vague 2 point 7).
        self._identity_url = self.url
        self.name = name or segments[-1]
        self.series_name = series_name or (segments[-2] if len(segments) > 1 else "")
        self._init_client(client)
        self._sleep = sleep
        self._load_lock = asyncio.Lock()
        self._pages_cache: _LoadedPages | None = None

    def _page_url(self, lang_id: LangId, base_url: str | None = None) -> str:
        base = (base_url or self.url).rstrip("/")
        # A season URL may itself name a language page
        # (.../saison1/vf/): language pages hang off its parent,
        # never off the language segment (.../saison1/vf/vostfr/).
        parent, _, last_segment = base.rpartition("/")
        if parent and last_segment in get_args(LangId):
            base = parent
        return f"{base}/{lang_id}/"

    async def _fetch_language_page(
        self, lang_id: LangId, base_url: str
    ) -> Response | None:
        """Fetch one language page through the seam; None means absent.

        A 404 marks the language as absent (skipped by the caller). A
        429 that survived the seam retries raises RateLimitedError
        naming the Retry-After header; any other error status or a
        residual 3xx raises the seam's SiteRequestError. Exhausted
        5xx/transport failures raise SiteRequestError from the seam.
        A 410 (Gone) is absent like a 404; a 403 stays fatal. The
        page is fetched from *base_url*, frozen for the whole batch,
        and this method never mutates the season URL: a followed
        redirect only yields an adoption candidate, decided after
        the batch (see ``_adopt_batch_url``), so one redirected
        language cannot steer the languages still queued behind the
        concurrency semaphore. An https->http downgrade to a host
        already reached over https in the chain is refused before
        any cleartext request (see get_without_downgrade).
        """
        page_url = self._page_url(lang_id, base_url)
        response = await get_without_downgrade(self.client, page_url, sleep=self._sleep)
        if response.status_code in (404, 410):
            return None
        if response.status_code == 429:
            delay = response.headers.get("Retry-After", "not provided")
            raise RateLimitedError(
                "Rate limited while loading HTML. Retry-After: " + bounded_field(delay)
            )
        if response.status_code >= 400 or is_redirect_status(response):
            raise error_for_response(response)
        return response

    @staticmethod
    def _adoption_candidate(response: Response, lang_id: LangId) -> str | None:
        """Season URL a fetched language page votes for, or None.

        The candidate is the parent of the final URL when it is
        still a valid page URL whose last segment is this language.
        Anything else (query, fragment, a reshaped path) votes for
        nothing; the resolver still resolves that page's players
        against its final language-page URL.
        """
        try:
            final_url = str(response.url)
        except RuntimeError:
            return None
        final = parse_http_url(final_url)
        segments = (
            [segment for segment in final.path.split("/") if segment]
            if final is not None
            else []
        )
        if (
            final is None
            or final.query
            or final.fragment
            or len(segments) <= 1
            or segments[-1] != lang_id
        ):
            return None
        candidate = f"{final.scheme}://{final.netloc}/{'/'.join(segments[:-1])}/"
        try:
            normalized, _site_url, _segments = validated_page_url(candidate, "Season")
        except ValueError:
            return None
        return normalized

    def _adopt_batch_url(self, base_url: str, candidates: list[str]) -> None:
        """Adopt a moved season URL after a batch, deterministically.

        Adoption contract: see ``adopted_page_url`` with
        ``path_change_votes=2`` -- candidates equal to *base_url*
        (no redirect, however spelled) are not moves, disagreement
        adopts nothing, a pure canonical-origin change is adopted
        from one language and a path change (another
        series/season) only when at least two languages agree,
        equivalent origin spellings counting as the same vote.
        Adoption runs once, after the whole batch has been parsed,
        so completion timing can never change which URLs the batch
        itself requests. Only usable (successfully parsed) pages
        vote, and a failed batch adopts nothing.
        """
        adopted = adopted_page_url(base_url, candidates, "Season", path_change_votes=2)
        if adopted is not None:
            self.url, self.site_url = adopted

    @staticmethod
    def _build_deferred_rows(
        data: PageData, resolver: LinkResolver
    ) -> list[DeferredPlayers]:
        """Transpose the epsN arrays into one DeferredPlayers per episode."""
        arrays = [data.players[n] for n in sorted(data.players)]
        rows = []
        for index in range(max(map(len, arrays), default=0)):
            refs = [a[index] if index < len(a) else "" for a in arrays]
            if not data.final_order and len(refs) > 1:
                refs[0], refs[1] = (refs[1], refs[0])
            kept = [r for r in refs if r]
            meta = (
                {
                    ref: data.link_meta[ref[5:]]
                    for ref in kept
                    if ref.startswith("lien:") and ref[5:] in data.link_meta
                }
                if data.link_meta or data.host_infos
                else None
            )
            rows.append(DeferredPlayers(kept, resolver, meta, data.host_infos or None))
        return rows

    def _map_vostfr_flag_to_missing_language(
        self, pages: list[SeasonLangPage], rows: _Rows
    ) -> None:
        """Reuse the vostfr page for the flag language when it is missing.

        Some vostfr pages carry another language's flag next to the
        VOSTFR label; when that language has no page of its own, the
        vostfr page (and its rows) also serves as that language.
        """
        mapping = {p.lang_id: p for p in pages}
        if "vostfr" not in mapping:
            return
        flag = _vostfr_flag(remove_some_js_comments(mapping["vostfr"].html))
        if flag in flagid2lang:
            targets = lang2ids[flagid2lang[flag]]  # type: ignore[index]
            if not any(target in mapping for target in targets):
                target = targets[0]
                pages.append(replace(mapping["vostfr"], lang_id=target))
                rows[target] = list(rows["vostfr"])

    async def get_all_pages(self, *, refresh: bool = False) -> list[SeasonLangPage]:
        """Fetch every language page that carries usable episode data.

        Pages and episode rows are cached under a lock: concurrent and
        repeat calls share one batch of GETs. ``refresh=True``
        explicitly invalidates the cache and refetches; a failed fetch
        is never cached and a failed refresh drops the stale cache.
        One page is fetched first -- the language named by the season
        URL when it ends with a language id, otherwise vostfr -- and
        its ``languesDispo`` declaration decides which other
        languages are fetched; when the declaration is absent or
        unreadable, or the first page answers 404/410, every
        language id is probed as before. Languages answering 404 are
        skipped, as are pages without a bdd script (logged as a
        warning). Raises
        ``EpisodeDataUnavailableError`` when no language page is
        usable, ``RateLimitedError`` on a persistent 429, and
        ``SiteRequestError`` on other request failures.
        Languages answering 410 are skipped like 404s. The returned
        pages are copies: mutating them does not corrupt the cache.
        Redirects never steer the batch: every language is fetched
        from the season URL as it stood when the batch started, and
        the season URL moves afterwards -- once usable pages have
        parsed -- only for a pure origin change, or a path change
        at least two usable languages agree on (see
        ``_adopt_batch_url``). A batch with no usable page adopts
        nothing.
        """
        pages, _rows = await self._load_pages(refresh=refresh)
        return [replace(page) for page in pages]

    async def _load_pages(self, *, refresh: bool) -> _LoadedPages:
        async with self._load_lock:
            if refresh:
                self._pages_cache = None
            if self._pages_cache is None:
                self._pages_cache = await self._fetch_all_pages()
            return self._pages_cache

    async def _fetch_all_pages(self) -> _LoadedPages:
        # Rows stay local to this fetch; concurrent callers wait on the
        # lock and share the cached result instead of a shared dict.
        pages: list[SeasonLangPage] = []
        rows: _Rows = {}
        # Frozen batch base: every language URL is built from the
        # season URL as it stands now, whatever redirects the batch
        # itself follows. Adoption is decided after the batch. A
        # season URL naming a language page (.../saison1/vf/) hangs
        # its language pages off the parent (.../saison1/).
        lang_ids = get_args(LangId)
        url_segment = self.url.rstrip("/").rsplit("/", 1)[-1]
        first_id = cast(LangId, url_segment) if url_segment in lang_ids else "vostfr"
        base_url = self.url
        if url_segment in lang_ids:
            base_url = self.url.rstrip("/").rsplit("/", 1)[0] + "/"
        semaphore = asyncio.Semaphore(_LANGUAGE_PAGE_CONCURRENCY)
        failed = False

        async def fetch_bounded(lang_id: LangId) -> Response | None:
            nonlocal failed
            async with semaphore:
                # A fatal failure frees its slot before gather
                # propagates it; never start a new fetch after one.
                if failed:
                    return None
                try:
                    return await self._fetch_language_page(lang_id, base_url)
                except BaseException:
                    failed = True
                    raise

        async def fetch_many(
            wanted: list[LangId],
        ) -> list[Response | None]:
            # Fetch with bounded concurrency, like search: at most
            # _LANGUAGE_PAGE_CONCURRENCY in flight. gather keeps the
            # wanted order in its results whatever the completion
            # order. 404s come back as None (tolerated); a persistent
            # 429 (or any other fetch failure) is fatal: sibling
            # fetches are cancelled and drained instead of running
            # detached, then the failure propagates.
            tasks = [asyncio.create_task(fetch_bounded(lang_id)) for lang_id in wanted]
            try:
                return await asyncio.gather(*tasks)
            except BaseException:
                # Cancellation included: gather already cancelled the
                # children when the caller cancelled us, so only
                # cancel the ones not already cancelling -- a second
                # cancel would interrupt their cleanup -- then drain
                # them all before propagating.
                for task in tasks:
                    if not task.done() and task.cancelling() == 0:
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise

        # Fetch one page first and read its languesDispo declaration:
        # only the declared languages are fetched after it, instead of
        # probing all nine ids and tolerating the 404s. A first page
        # answering 404/410, carrying no usable bdd data, or declaring
        # nothing readable falls back to probing every other id, as
        # before; the first page itself is never fetched twice. A
        # fatal failure on the first page propagates before any other
        # fetch starts.
        first_response = await self._fetch_language_page(first_id, base_url)
        first_data: PageData | None = None
        first_error: LinkError | None = None
        if first_response is not None:
            try:
                first_data = parse_page(first_response.text)
            except LinkError as exc:
                first_error = exc
        declared = first_data.languages if first_data is not None else None
        if declared:
            wanted = [
                lang_id
                for lang_id in lang_ids
                if lang_id in declared and lang_id != first_id
            ]
        else:
            wanted = [lang_id for lang_id in lang_ids if lang_id != first_id]
        responses: dict[LangId, Response | None] = dict(
            zip(wanted, await fetch_many(wanted))
        )
        responses[first_id] = first_response
        # Parse first, adopt afterwards: only a usable page votes
        # for moving the season URL, in LangId order, so a batch
        # whose pages are all unusable (or whose redirected pages
        # are) can never commit the adoption before failing.
        candidates: list[str] = []
        for lang_id in lang_ids:
            response = responses.get(lang_id)
            if response is None:
                continue
            page_url = self._page_url(lang_id, base_url)
            if lang_id == first_id and first_data is not None:
                data = first_data
            elif lang_id == first_id and first_error is not None:
                logger.warning("Language page skipped (%s): %s", page_url, first_error)
                continue
            else:
                try:
                    data = parse_page(response.text)
                except LinkError as exc:
                    logger.warning("Language page skipped (%s): %s", page_url, exc)
                    continue
            # The sync bridge resolves through an isolated resolver
            # with a fresh client: when this season owns its client
            # (an internal one), the factory rebuilds the same kind;
            # with an injected client, the resolver falls back to the
            # internal default instead of cloning the injection.
            client_factory = make_internal_client if self._owns_client else None
            resolver = LinkResolver(
                self.client,
                str(response.url),
                sleep=self._sleep,
                client_factory=client_factory,
            )
            resolver.data = data
            rows[lang_id] = self._build_deferred_rows(data, resolver)
            pages.append(SeasonLangPage(lang_id=lang_id, html=response.text))
            if (candidate := self._adoption_candidate(response, lang_id)) is not None:
                candidates.append(candidate)
        self._map_vostfr_flag_to_missing_language(pages, rows)
        if not pages:
            raise EpisodeDataUnavailableError(
                "No page with usable bdd data: " + self.url
            )
        self._adopt_batch_url(base_url, candidates)
        return pages, rows

    def _unsupported_episode_format(
        self, name: str, page_url: str
    ) -> EpisodeDataUnavailableError:
        return EpisodeDataUnavailableError(
            f"Unsupported episode name format '{name}' for {self.series_name} - {self.name} ({page_url}). Anime-Sama's page structure may have changed."
        )

    @staticmethod
    def _parse_episode_call_args(args_string: str) -> tuple | None:
        """Literal-eval one call's arguments; None skips the call."""
        if not args_string:
            return ()
        # Parenthesised so a call split over several lines still
        # parses as one tuple.
        args = literal_eval(node_or_string="(" + args_string + ",)")
        return args if type(args) is tuple else None

    @staticmethod
    def _episode_name_range(
        start: int, stop: int, number_of_episodes_max: int
    ) -> list[str]:
        width = len(str(number_of_episodes_max))
        return [f"Episode {n}{' ' * (width - len(str(n)))}" for n in range(start, stop)]

    @staticmethod
    def _call_label(function: str, inner: str) -> str:
        """``function(inner)`` label for error messages, safely truncated."""
        label = f"{function}({inner})"
        return label if len(label) <= 80 else label[:77] + "..."

    def _episode_number(self, function: str, value: object, page_url: str) -> int:
        """Integer episode number from a call argument.

        Accepts ints, integral floats, and numeric strings (the
        historical ``int()`` leniency); anything else — booleans,
        fractional floats, non-scalars — is an unsupported format.
        """
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise self._unsupported_episode_format(
                self._call_label(function, repr(value)), page_url
            )
        if isinstance(value, float) and not value.is_integer():
            raise self._unsupported_episode_format(
                self._call_label(function, repr(value)), page_url
            )
        try:
            return int(value)
        except (ValueError, OverflowError):
            raise self._unsupported_episode_format(
                self._call_label(function, repr(value)), page_url
            ) from None

    def _special_episode_name(self, function: str, args: tuple, page_url: str) -> str:
        """Name for a newSP/newSPF call; both need their one argument.

        ``newSPF`` carries the full episode name, so its argument
        must be a non-blank string. ``newSP`` carries a suffix, so
        its argument must be a non-blank string or a non-negative
        integer. Anything else is an unsupported format: returning
        it unchecked would put a non-string (or garbage) name on
        the episode and crash downstream.
        """
        if not args:
            raise self._unsupported_episode_format(f"{function}()", page_url)
        value = args[0]
        if function == "newSPF":
            if isinstance(value, str) and value.strip():
                return value
        elif (isinstance(value, str) and value.strip()) or (
            isinstance(value, int) and not isinstance(value, bool) and value >= 0
        ):
            return f"Episode {value}"
        raise self._unsupported_episode_format(
            self._call_label(function, repr(value)), page_url
        )

    def _episode_names_from_call(
        self,
        call: str,
        page_url: str,
        number_of_episodes: int,
        names_so_far: int,
        number_of_episodes_max: int,
    ) -> tuple[list[str], bool]:
        """Names one resetListe call contributes; True ends the list."""
        call_start = call.find("(")
        if call_start == -1 or not call.endswith(")"):
            raise self._unsupported_episode_format(
                call if len(call) <= 80 else call[:77] + "...", page_url
            )
        function, args_string = call[:call_start], call[call_start + 1 : -1]
        try:
            args = self._parse_episode_call_args(args_string)
            if args is None:
                return [], False
            match function:
                case "creerListe":
                    if len(args) < 2:
                        return [], False
                    start = self._episode_number(function, args[0], page_url)
                    end = self._episode_number(function, args[1], page_url)
                    if start < 0 or end < start:
                        raise self._unsupported_episode_format(
                            self._call_label(function, f"{start}, {end}"), page_url
                        )
                    # Cap the generated names at the episodes still
                    # missing: names beyond the player rows are
                    # dropped when merging anyway, so an oversized
                    # range must not allocate an unbounded list.
                    remaining = max(0, number_of_episodes - names_so_far)
                    stop = min(end + 1, start + remaining)
                    return (
                        self._episode_name_range(start, stop, number_of_episodes_max),
                        False,
                    )
                case "finirListe" | "finirListeOP":
                    if not args:
                        return [], True
                    start = self._episode_number(function, args[0], page_url)
                    if start < 0:
                        raise self._unsupported_episode_format(
                            self._call_label(function, repr(args[0])), page_url
                        )
                    remaining = max(0, number_of_episodes - names_so_far)
                    return (
                        self._episode_name_range(
                            start, start + remaining, number_of_episodes_max
                        ),
                        True,
                    )
                case "newSP" | "newSPF":
                    return [self._special_episode_name(function, args, page_url)], False
                case name:
                    raise self._unsupported_episode_format(name, page_url)
        except (
            SyntaxError,
            ValueError,
            TypeError,
            OverflowError,
            RecursionError,
        ) as exc:
            raise EpisodeDataUnavailableError(
                f"Could not parse episode name format '{function}' for {self.series_name} - {self.name} ({page_url}). Anime-Sama's page structure may have changed."
            ) from exc

    @staticmethod
    def _split_episode_calls(functions: str) -> list[str]:
        """Split resetListe calls on ';'/newlines outside quoted strings.

        A plain split broke names containing ';' or a newline and the
        trailing [:-1] drop lost a final call with no terminator.
        Quotes (backslash escapes included), // comments and
        parenthesis depth are tracked, so separators inside a string
        or a multiline call do not split; a raw newline inside quotes
        is escaped for literal_eval, and the last chunk is kept.
        """
        calls: list[str] = []
        current: list[str] = []
        quote = ""
        escaped = comment = False
        depth = braces = index = 0

        def flush() -> None:
            nonlocal current
            if call := "".join(current).strip():
                calls.append(call)
            current = []

        while index < len(functions):
            char = functions[index]
            index += 1
            if comment:
                if char == "\n":
                    comment = False
                    if depth == 0:
                        flush()
                continue
            if quote:
                if escaped:
                    escaped = False
                    current.append(char)
                elif char == "\\":
                    escaped = True
                    current.append(char)
                elif char == quote:
                    quote = ""
                    current.append(char)
                elif char in "\r\n":
                    current.append("\\n")
                    if char == "\r" and functions[index : index + 1] == "\n":
                        index += 1
                else:
                    current.append(char)
                continue
            if char == "/" and functions[index : index + 1] == "/":
                comment = True
                index += 1
            elif char in "'\"`":
                quote = char
                current.append(char)
            elif char == "(":
                depth += 1
                current.append(char)
            elif char == ")":
                depth = max(0, depth - 1)
                current.append(char)
            elif char == "{":
                braces += 1
                current.append(char)
            elif char == "}":
                if braces == 0:
                    # Closing brace of the resetListe block; a '}'
                    # inside quotes or a comment never reaches here.
                    flush()
                    return calls
                braces -= 1
                current.append(char)
            elif char in ";\n\r" and depth == 0:
                flush()
            else:
                current.append(char)
        flush()
        return calls

    def _get_episodes_names(
        self, page: SeasonLangPage, number_of_episodes: int, number_of_episodes_max: int
    ) -> list[str]:
        html = remove_some_js_comments(page.html)
        # Locate resetListe on the masked view (a fake in a //
        # comment or a string is blanked there, so it cannot win
        # as the last match); split the calls from the
        # comment-free view at the same offset.
        clean, masked = page_js_views(html)
        starts = [
            match.end() for match in re.finditer(r"resetListe\(\); *[\n\r]+\t*", masked)
        ]
        page_url = self._page_url(page.lang_id)
        if not starts:
            raise EpisodeDataUnavailableError(
                f"Could not find episode names for {self.series_name} - {self.name} ({page_url})."
            )
        functions_list = self._split_episode_calls(clean[starts[-1] :])
        episodes_name: list[str] = []
        # Names stop at player rows + 1 (audit tour 4 point 13):
        # range calls are already capped at the rows still missing,
        # but each newSP/newSPF call appended one name, so a trapped
        # page could build tens of thousands. The extra name keeps
        # the name/player mismatch detectable in episodes(); excess
        # newSP/newSPF calls are counted, not constructed or
        # validated, and the counted total is warned below.
        cap = number_of_episodes + 1
        excess = 0
        for function in functions_list:
            if len(episodes_name) >= cap:
                name = function.split("(", 1)[0]
                if name in ("finirListe", "finirListeOP"):
                    break
                if name in ("newSP", "newSPF"):
                    excess += 1
                continue
            names, finished = self._episode_names_from_call(
                function,
                page_url,
                number_of_episodes,
                len(episodes_name),
                number_of_episodes_max,
            )
            episodes_name += names
            if finished:
                break
        if excess:
            logger.warning(
                "Episode names truncated (%s): at least %d episode "
                "names for %d player rows; keeping the first %d.",
                page_url,
                len(episodes_name) + excess,
                number_of_episodes,
                cap,
            )
        return episodes_name

    @staticmethod
    def _extend_episodes(
        current: list[tuple[str, Languages]],
        new: tuple[SeasonLangPage, list[str], Sequence[Players]],
    ) -> list[tuple[str, Languages]]:
        """
        Extend a list of episodes AKA (name, languages) from a list names and players corresponding
        to a language while preserving the relative order of names.
        This function is intended to be used with reduce.
        """
        page, names, players_list = new
        # Index the remaining positions per name (FIFO) so each lookup
        # is O(1): rescanning and re-slicing ``current`` for every new
        # name was quadratic at the 10 000-name cap. Positions already
        # emitted (< curr_done) are dropped lazily on lookup, which
        # preserves order and duplicate consumption exactly.
        remaining: dict[str, deque[int]] = {}
        for pos, (name_current, _languages) in enumerate(current):
            remaining.setdefault(name_current, deque()).append(pos)
        fusion = []
        curr_done = 0
        for name_new, players in zip(names, players_list):
            positions = remaining.get(name_new)
            while positions and positions[0] < curr_done:
                positions.popleft()
            if positions:
                pos = positions.popleft()
                current[pos][1][page.lang_id] = players
                fusion.extend(current[curr_done : pos + 1])
                curr_done = pos + 1
            else:
                fusion.append((name_new, Languages({page.lang_id: players})))
        fusion.extend(current[curr_done:])
        return fusion

    async def episodes(self, *, refresh: bool = False) -> list[Episode]:
        """Return the season's episodes, merged across languages.

        Language pages are cached (see ``get_all_pages``); pass
        ``refresh=True`` to explicitly invalidate and refetch. A
        language whose episode names cannot be parsed is skipped
        with a warning while another language contributes episodes;
        empty names with player rows isolate it the same way, and a
        name/player count mismatch warns with both counts and pairs
        only up to the shorter list. Names stop at player rows + 1:
        excess newSP/newSPF calls are counted and warned with the
        counted total instead of being constructed.
        Raises ``EpisodeDataUnavailableError`` when episode data or
        players cannot be retrieved or parsed (unknown or malformed
        page formats included), and propagates ``RateLimitedError``
        / ``SiteRequestError`` from page fetches. Each call returns
        fresh episodes with copied player lists: mutating them does
        not corrupt the cached rows for the next call.
        """
        pages, rows = await self._load_pages(refresh=refresh)
        players_list = [rows[page.lang_id] for page in pages]
        if not any(players_list):
            raise EpisodeDataUnavailableError(
                f"Could not parse episode players for {self.series_name} - {self.name} ({self.url}). Anime-Sama's page structure may have changed."
            )
        number_of_episodes_max = max(
            len(episodes_page) for episodes_page in players_list
        )
        # A language whose episode names are unreadable (missing,
        # malformed or empty resetListe block while player rows
        # exist) is isolated like a page without bdd data: skipped
        # with a warning while another language can contribute
        # episodes; its error only propagates when none can.
        usable: list[tuple[SeasonLangPage, list[str], list[DeferredPlayers]]] = []
        failures: list[tuple[SeasonLangPage, EpisodeDataUnavailableError]] = []
        for page, episodes_page in zip(pages, players_list):
            try:
                names = self._get_episodes_names(
                    page, len(episodes_page), number_of_episodes_max
                )
            except EpisodeDataUnavailableError as exc:
                failures.append((page, exc))
            else:
                if not names and episodes_page:
                    # resetListe present but contributing no call:
                    # the names are as unreadable as a missing
                    # block, so isolate the language instead of
                    # letting zip drop its player rows in silence.
                    failures.append(
                        (
                            page,
                            EpisodeDataUnavailableError(
                                f"Could not find episode names for "
                                f"{self.series_name} - {self.name} "
                                f"({self._page_url(page.lang_id)})."
                            ),
                        )
                    )
                else:
                    usable.append((page, names, episodes_page))
        if failures:
            if not any(names and players for _, names, players in usable):
                raise failures[0][1]
            for page, failure in failures:
                page_url = self._page_url(page.lang_id)
                logger.warning("Language page skipped (%s): %s", page_url, failure)
            # The dropped language must not pad the kept names either:
            # re-parse them against the survivors' widest player list.
            survivors_max = max(len(players) for _, _, players in usable)
            if survivors_max != number_of_episodes_max:
                usable = [
                    (
                        page,
                        self._get_episodes_names(page, len(players), survivors_max),
                        players,
                    )
                    for page, _names, players in usable
                ]
        for page, names, players in usable:
            if len(names) != len(players):
                # zip in _extend_episodes pairs only the shorter
                # list: say so with both counts instead of dropping
                # the excess names/rows silently. No names are
                # invented for extra rows and no player-less
                # episodes are created for extra names.
                logger.warning(
                    "Episode name/player count mismatch (%s): %d "
                    "episode names for %d player rows; pairing the "
                    "first %d.",
                    self._page_url(page.lang_id),
                    len(names),
                    len(players),
                    min(len(names), len(players)),
                )
        episodes: list[tuple[str, Languages]] = reduce(
            self._extend_episodes, usable, []
        )
        return [
            Episode(languages, self.series_name, self.name, name, index)
            for index, (name, languages) in enumerate(episodes, start=1)
        ]

    def __repr__(self) -> str:
        return f"Season({self.name!r}, {self.series_name!r})"

    def __str__(self) -> str:
        return self.name

    def __eq__(self, value: object) -> bool:
        if not isinstance(value, Season):
            return False
        return self._identity_url == value._identity_url

    def __hash__(self) -> int:
        # __eq__ compares construction URLs only, so the hash must
        # too -- and that URL never moves, unlike ``url``.
        return hash(self._identity_url)
