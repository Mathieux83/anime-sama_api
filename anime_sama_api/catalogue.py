import asyncio
import logging
import re
import warnings
from collections.abc import Awaitable, Callable, Iterable, Sequence
from html.parser import HTMLParser
from typing import Literal, get_args

from httpx import AsyncClient

from .langs import Lang, flags
from .link_resolver import page_js_views
from .season import Season, validated_page_url
from .site_http import (
    OwnedClientMixin,
    SiteRequestError,
    error_for_response,
    get_without_downgrade,
    is_definitive_failure,
    is_redirect_status,
    safe_url,
)
from .utils import (
    bounded_int,
    clean_html,
    decoded_traversal,
    parse_http_url,
    remove_some_js_comments,
)

Type = Literal["Anime", "Film", "Scans", "Webtoon", "Autres"]
State = Literal["À venir", "En cours", "Terminé", "Annulé", "En pause"]

logger = logging.getLogger(__name__)

# Season names and links are short; bounding each panneauAnime
# argument keeps the scan linear on a trapped page (audit tour 3,
# finding 1: the old regex took 34 s on 20 KiB of unclosed calls).
_MAX_PANNEAU_ARG = 512
_MAX_PANNEAU_SPACES = 64

# Season cap (audit tour 4 point 13): a trapped catalogue page
# could declare tens of thousands of panneauAnime calls. Real
# catalogues carry at most a few dozen seasons, so the bound sits
# far above the real markup. Contract, like the search
# pagination cap: truncation with one warning, never silent --
# the first calls are kept and the scan stops at the first excess
# call instead of constructing the rest.
_MAX_PANNEAU_CALLS = 500


def _quoted_arg(page: str, start: int) -> tuple[str, int] | None:
    """Bounded double-quoted argument at *start*, or None.

    Returns the raw value (escapes kept, as the old regex returned
    them) and the index just past the closing quote. A newline or
    an argument longer than the bound fails the call.
    """
    limit = min(len(page), start + _MAX_PANNEAU_ARG + 1)
    index = start
    while index < limit:
        char = page[index]
        if char == "\\":
            index += 2
            continue
        if char == '"':
            return page[start:index], index + 1
        if char in "\r\n":
            return None
        index += 1
    return None


def _panneau_anime_calls(clean: str, masked: str) -> list[tuple[str, str]]:
    """(name, link) of each panneauAnime call, in page order.

    Linear scan replacing the old regex: calls are located on the
    masked JS view (a fake call in a comment, string, template or
    regex is blanked there) and their arguments are read from the
    comment-free view at the same offsets. The search position
    only moves forward and each argument is bounded, so unclosed
    calls cannot make later calls rescan the whole page. The link
    keeps the old shape: the ``vostfr``/``vf`` suffix is stripped.
    At most ``_MAX_PANNEAU_CALLS`` calls are kept: the first valid
    excess call warns once and ends the scan (truncation contract,
    see the cap comment above).
    """
    marker = 'panneauAnime("'
    calls: list[tuple[str, str]] = []
    pos = 0
    while True:
        start = masked.find(marker, pos)
        if start == -1:
            return calls
        pos = start + len(marker)
        name_arg = _quoted_arg(clean, pos)
        if name_arg is None or not name_arg[0]:
            continue
        name, index = name_arg
        if index >= len(clean) or clean[index] != ",":
            continue
        index += 1
        spaces = 0
        while (
            index < len(clean) and clean[index] == " " and spaces < _MAX_PANNEAU_SPACES
        ):
            index += 1
            spaces += 1
        if index >= len(clean) or clean[index] != '"':
            continue
        link_arg = _quoted_arg(clean, index + 1)
        if link_arg is None:
            continue
        link, index = link_arg
        suffix = next((lang for lang in ("vostfr", "vf") if link.endswith(lang)), None)
        if suffix is None or len(link) <= len(suffix):
            continue
        if index >= len(clean) or clean[index] != ")":
            continue
        if len(calls) >= _MAX_PANNEAU_CALLS:
            logger.warning(
                "panneauAnime seasons truncated at %d per catalogue; "
                "excess calls are not parsed",
                _MAX_PANNEAU_CALLS,
            )
            return calls
        calls.append((name, link[: -len(suffix)]))
        pos = index + 1
        if pos < len(clean) and clean[pos] == ";":
            pos += 1


class _CataloguePageParser(HTMLParser):
    """Linear scan for the oe-infos pairs and the synopsis text.

    Replaces the ``<dl ...>(.*?)</dl>`` / ``<p id=synopsisText>``
    regexes, quadratic on unclosed blocks. Captured text is plain
    (entities decoded by the parser, tags become a space, as
    ``clean_html`` did on the captured HTML), whitespace-collapsed.
    Unclosed dt/dd/p elements yield nothing, as before.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.values: dict[str, list[str]] = {}
        self.synopsis = ""
        self._synopsis_done = False
        self._info_depth = 0
        self._capture: str | None = None
        self._parts: list[str] = []
        self._label: str | None = None

    def _start_capture(self, kind: str) -> None:
        self._capture = kind
        self._parts = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "dl" and (
            self._info_depth
            or re.search(r"\boe-infos\b", attributes.get("class") or "", re.IGNORECASE)
        ):
            self._info_depth += 1
        if self._capture is not None:
            self._parts.append(" ")
        elif (
            tag == "p"
            and not self._synopsis_done
            and re.search(
                r"\bsynopsisText\b", attributes.get("id") or "", re.IGNORECASE
            )
        ):
            self._start_capture("synopsis")
        elif self._info_depth and tag == "dt":
            self._label = None
            self._start_capture("dt")
        elif self._info_depth and tag == "dd" and self._label is not None:
            self._start_capture("dd")

    def handle_endtag(self, tag: str) -> None:
        if tag == "dl" and self._info_depth:
            self._info_depth -= 1
            if not self._info_depth:
                self._label = None
                if self._capture in ("dt", "dd"):
                    self._capture = None
            return
        if self._capture == tag or (self._capture == "synopsis" and tag == "p"):
            cleaned = " ".join("".join(self._parts).split())
            if self._capture == "dt":
                self._label = cleaned.casefold()
            elif self._capture == "dd" and self._label is not None:
                self.values.setdefault(self._label, []).append(cleaned)
                self._label = None
            elif self._capture == "synopsis":
                self.synopsis = cleaned
                self._synopsis_done = True
            self._capture = None
        elif self._capture is not None:
            self._parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._capture is not None:
            self._parts.append(data)
        elif self._label is not None and data.strip():
            # Only whitespace may sit between </dt> and <dd>.
            self._label = None


def _parse_catalogue_page(page: str) -> _CataloguePageParser:
    parser = _CataloguePageParser()
    parser.feed(page)
    parser.close()
    return parser


_CORRESPONDENCE_PREFIX_RE = re.compile(r"Correspondance\s*:", re.IGNORECASE)
_STRONG_END_RE = re.compile(r"</strong>", re.IGNORECASE)
_SPAN_END_RE = re.compile(r"</span>", re.IGNORECASE)
_LEADING_WS_RE = re.compile(r"\s*")


def _news_text(page: str) -> str:
    """News line after the ``Actualité`` marker, or "" when absent.

    Linear replacement for ``Actualité.+?>(.+?)<`` (cubic on a
    trapped page, audit tour 4 point 2), with the same capture:
    on the marker's line, the earliest ``>`` that still leaves
    room for a non-empty capture and its closing ``<``, then the
    capture up to the first such ``<``. A line without that shape
    cannot match from a later marker on the same line either, so
    the scan skips straight to the next line.
    """
    marker = "Actualité"
    pos = 0
    while True:
        start = page.find(marker, pos)
        if start == -1:
            return ""
        line_end = page.find("\n", start)
        if line_end == -1:
            line_end = len(page)
        gt = page.find(">", start + len(marker) + 1, line_end)
        if gt != -1 and gt <= page.rfind("<", gt, line_end) - 2:
            lt = page.find("<", gt + 2, line_end)
            return clean_html(page[gt + 1 : lt])
        pos = line_end + 1


def _correspondence_text(page: str) -> str:
    """Correspondence note after its ``<strong>`` label, or "".

    Linear replacement for the lazy ``Correspondance\\s*:.*?</strong>
    \\s*(.*?)</span>`` regex (cubic on a trapped page, audit
    tour 4 point 2), with the same capture: the first
    ``</strong>`` after the label colon, leading space skipped,
    up to the first ``</span>``. Without a ``</span>`` after that
    first ``</strong>``, a later one cannot help either, so one
    literal search of each kind settles it.
    """
    prefix = _CORRESPONDENCE_PREFIX_RE.search(page)
    if prefix is None:
        return ""
    strong = _STRONG_END_RE.search(page, prefix.end())
    if strong is None:
        return ""
    span = _SPAN_END_RE.search(page, strong.end())
    if span is None:
        return ""
    leading = _LEADING_WS_RE.match(page, strong.end())
    start = leading.end() if leading else strong.end()
    return clean_html(page[start : span.start()])


def _raise_for_unknown_languages(languages: Iterable[str]) -> None:
    unknown = sorted(set(languages) - set(get_args(Lang)))
    if unknown:
        raise ValueError(
            f"Unknown catalogue language(s) {unknown!r}: "
            f"expected one of {sorted(get_args(Lang))}."
        )


class Catalogue(OwnedClientMixin):
    """One Anime-Sama catalogue entry (a series, film, or scan).

    Metadata (``name``, ``types``, ``languages``, ``image_url``...)
    comes from listing pages; page-backed details (``seasons()``,
    ``synopsis()``, ``state()``...) fetch the catalogue page once
    through the shared seam and cache it. A definitive failure
    (4xx except 408/429) is remembered and re-raised without a new
    GET; transient failures are retried by the seam and never
    remembered until ``page(refresh=True)`` (or
    ``seasons(refresh=True)``) explicitly refetches. Failures raise
    ``SiteRequestError``, including a fetch after the owning parent
    was closed: a catalogue returned by ``AnimeSama.search()``
    shares its parent's client, so closing the parent closes that
    client (an already cached page is still served without a GET).
    Construction
    raises ``ValueError`` when *url* is not an absolute http(s)
    page URL with a host and a non-empty path, without userinfo,
    whitespace, dot segments, query or fragment, or when
    *languages* contains a value that is not a ``Lang``. The
    collection arguments are copied, so later mutation of the
    caller's lists/sets does not change the catalogue (and the
    reverse). Identity (``__eq__``/``__hash__``) is the construction
    URL and never moves; a redirect may move ``url`` only for a pure
    origin change with an identical catalogue path (the legitimate
    domain migration), never to a different catalogue path.
    """

    def __init__(
        self,
        url: str,
        name: str = "",
        alternative_names: Sequence[str] | None = None,
        genres: Sequence[str] | None = None,
        types: set[Type] | None = None,
        languages: set[Lang] | None = None,
        image_url: str = "",
        client: AsyncClient | None = None,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        # Defensive copies: never alias the caller's collections.
        alternative_names = list(alternative_names or [])
        genres = list(genres or [])
        types = set(types or ())
        languages = set(languages or ())
        _raise_for_unknown_languages(languages)

        self.url, self.site_url, segments = validated_page_url(url, "Catalogue")
        # Immutable identity for __eq__/__hash__: ``url`` may later
        # move on a legitimate origin migration, and a hash that
        # moves with it would corrupt any set/dict holding this
        # catalogue (tour 5 vague 2 point 7).
        self._identity_url = self.url
        self._init_client(client)

        self.name = name or segments[-1]

        self._page: str | None = None
        self._page_error: SiteRequestError | None = None
        self._page_lock = asyncio.Lock()
        self._sleep = sleep
        self.alternative_names = alternative_names
        self.genres = genres
        self.types = types
        self.languages = languages
        self.image_url = image_url

    async def page(self, *, refresh: bool = False) -> str:
        """Return the catalogue page HTML, fetching and caching it once.

        ``refresh=True`` explicitly invalidates the cached page (or
        the remembered definitive failure) and refetches, at parity
        with ``Season.episodes(refresh=...)``; a failed refresh drops
        the stale cache. Without it, a cached page or remembered
        definitive failure is served without a GET. Raises
        ``SiteRequestError`` on failure, including when the shared
        client was closed by its owner.
        """
        if not refresh:
            if self._page is not None:
                return self._page
            if self._page_error is not None:
                raise self._page_error
        async with self._page_lock:
            if refresh:
                self._page = None
                self._page_error = None
            else:
                # Re-check under the lock: a concurrent caller may have
                # fetched the page (or definitively failed) while we
                # waited, so only the first caller issues a GET.
                if self._page is not None:
                    return self._page
                if self._page_error is not None:
                    raise self._page_error
            return await self._fetch_page()

    async def _fetch_page(self) -> str:
        # Errors raised by the fetch seam are transient (transport
        # failures and 5xx after retries): never remember them, so a
        # later call re-issues a GET and can recover. Redirects are
        # followed hop by hop and an https->http downgrade to a host
        # already reached over https is refused before any cleartext
        # request (see get_without_downgrade); that refusal is not
        # remembered either. A closed shared client raises
        # SiteRequestError from the seam (get_with_retries, per hop),
        # like every other child fetch.
        response = await get_without_downgrade(self.client, self.url, sleep=self._sleep)

        if response.is_error or is_redirect_status(response):
            error = error_for_response(response)
            # Only definitive failures are remembered; transient
            # statuses re-issue a GET on the next call.
            if is_definitive_failure(response.status_code):
                self._page_error = error
            raise error

        # Adopt the final URL after redirects only for a pure
        # origin change (scheme/host moved, catalogue path
        # identical): the legitimate domain migration, so season
        # links resolve against the origin that served the page. A
        # different catalogue path is another series -- one redirect
        # is a single vote, unlike Season's concordant languages
        # (tour 4 vague 1 point 5) -- so it is never adopted; the
        # page is still used as fetched and seasons resolve under
        # the requested catalogue. An invalid final URL
        # (query/fragment) likewise keeps the requested URL.
        try:
            final_url = str(response.url)
        except RuntimeError:
            final_url = self.url
        try:
            candidate, site_url, _ = validated_page_url(final_url, "Catalogue")
        except ValueError:
            candidate, site_url = self.url, self.site_url
        base = parse_http_url(self.url)
        target = parse_http_url(candidate)
        if base is not None and target is not None:
            same_path = [s for s in base.path.split("/") if s] == [
                s for s in target.path.split("/") if s
            ]
            origin_changed = (target.scheme, target.netloc) != (
                base.scheme,
                base.netloc,
            )
            if origin_changed and same_path:
                self.url, self.site_url = candidate, site_url
        self._page = response.text
        return self._page

    async def seasons(self, *, refresh: bool = False) -> list[Season]:
        """Return the seasons linked from the catalogue page.

        ``refresh=True`` refetches the catalogue page first (see
        ``page(refresh=...)``); the returned seasons share this
        catalogue's client. A page declaring more than 500 seasons
        is truncated to the first 500 with a warning (see
        ``_MAX_PANNEAU_CALLS``).
        """
        page = remove_some_js_comments(string=await self.page(refresh=refresh))
        # The linear scanner locates calls on the masked view (a
        # fake panneauAnime in a // comment or a string is blanked
        # there) and reads name/link from the comment-free view at
        # the same offsets, with bounded arguments.
        clean, masked = page_js_views(page)

        seasons: list[Season] = []
        for name, link in _panneau_anime_calls(clean, masked):
            segments = link.removesuffix("/").split("/")
            try:
                if any(char in link for char in ":\\?#") or any(
                    segment == "" or decoded_traversal(segment) is not None
                    for segment in segments
                ):
                    raise ValueError("invalid season link")
                seasons.append(
                    Season(
                        url=self.url + link,
                        name=name,
                        series_name=self.name,
                        client=self.client,
                        sleep=self._sleep,
                    )
                )
            except ValueError:
                logger.warning(
                    "seasons: skipping invalid season link %r on %s",
                    safe_url(link),
                    safe_url(self.url),
                )
        return seasons

    async def _info_values(self) -> dict[str, list[str]]:
        return _parse_catalogue_page(await self.page()).values

    async def _info_text(self, label: str) -> str | None:
        values = (await self._info_values()).get(label, [])
        return values[0] if values else None

    async def _info_int(self, labels: tuple[str, ...], pattern: str) -> int | None:
        info = await self._info_values()
        for label in labels:
            for value in info.get(label, []):
                match = re.search(pattern, value)
                if match:
                    parsed = bounded_int(match.group(0))
                    if parsed is not None:
                        return parsed
        return None

    async def news(self) -> str:
        """Return the catalogue's news line, or "" when absent."""
        return _news_text(await self.page())

    async def state(self) -> str:
        """Return the release state (a ``State`` literal), or "" when unknown."""
        state = await self._info_text("statut")
        if state is None or state in get_args(State):
            return state or ""
        logger.warning(
            f"Error while parsing '{state}'. \nPlease report this to the developer with URL: {self.url}",
        )
        return ""

    async def year(self) -> int | None:
        """Return the release year from the info block, or None."""
        labels = ("diffusion", "année", "année de sortie", "début")
        return await self._info_int(labels, r"\b(?:19|20)\d{2}\b")

    async def episode_count(self) -> int | None:
        """Return the announced episode count, or None."""
        return await self._info_int(("épisodes",), r"\d+")

    async def chapter_count(self) -> int | None:
        """Deprecated: Anime-Sama no longer provides chapter counts."""
        warnings.warn(
            "chapter_count is deprecated: Anime-Sama no longer provides chapter counts",
            DeprecationWarning,
            stacklevel=2,
        )
        return await self._info_int(("chapitres",), r"\d+")

    async def creator(self) -> str:
        """Return the creator (author) name, or "" when absent."""
        return await self._info_text("auteur") or ""

    async def studio(self) -> str:
        """Return the studio name, or "" when absent."""
        return await self._info_text("studio") or ""

    async def correspondence(self) -> str:
        """Return the episode/chapter correspondence note, or ""."""
        return _correspondence_text(await self.page())

    async def synopsis(self) -> str:
        """Return the synopsis text, or "" when absent."""
        return _parse_catalogue_page(await self.page()).synopsis

    async def is_mature(self) -> bool:
        """Return True if the catalogue contain a warning about adult content"""
        # Bounded to the yellow alert div itself: the phrase must appear
        # inside it (no crossing its </div>), near its start.
        return (
            re.search(
                r"""<div\b[^>]*\bclass\s*=\s*["'][^"']*\byellow\b[^"']*["'][^>]*>"""
                r"(?:(?!</div\s*>)[\s\S]){0,1000}?public averti",
                await self.page(),
                re.IGNORECASE,
            )
            is not None
        )

    @property
    def is_anime(self) -> bool:
        """True when the catalogue type includes "Anime"."""
        return "Anime" in self.types

    @property
    def is_manga(self) -> bool:
        """True when the catalogue type includes "Scans"."""
        return "Scans" in self.types

    @property
    def is_film(self) -> bool:
        """True when the catalogue type includes "Film"."""
        return "Film" in self.types

    @property
    def is_other(self) -> bool:
        """True when the catalogue type includes "Autres"."""
        return "Autres" in self.types

    @property
    def fancy_name(self) -> str:
        """Name with alternative names and flags, plain text (no markup)."""
        # ``languages`` stays a public mutable set: an unknown value
        # added after construction is a clear error, not a KeyError.
        _raise_for_unknown_languages(self.languages)
        names = [""] + list(self.alternative_names) if self.alternative_names else []
        return f"{self.name}{' - '.join(names)} {' '.join(flags[lang] for lang in sorted(self.languages, key=get_args(Lang).index) if lang != 'VOSTFR')}".rstrip()

    def __repr__(self) -> str:
        return f"Catalogue({self.url!r}, {self.name!r})"

    def __str__(self) -> str:
        return self.fancy_name

    def __eq__(self, value: object) -> bool:
        if not isinstance(value, Catalogue):
            return False
        return self._identity_url == value._identity_url

    def __hash__(self) -> int:
        # __eq__ compares construction URLs only, so the hash must
        # too -- and that URL never moves, unlike ``url``.
        return hash(self._identity_url)
