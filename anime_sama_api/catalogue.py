import asyncio
import logging
import re
import warnings
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Literal, get_args

from httpx import AsyncClient

from .langs import Lang, flags
from .link_resolver import _page_js_views
from .season import Season, _validated_page_url
from .site_http import (
    OwnedClientMixin,
    SiteRequestError,
    _safe_url,
    error_for_response,
    get_with_retries,
    is_definitive_failure,
    is_redirect_status,
)
from .utils import (
    _bounded_int,
    _decoded_traversal,
    clean_html,
    remove_some_js_comments,
)

Type = Literal["Anime", "Film", "Scans", "Webtoon", "Autres"]
State = Literal["À venir", "En cours", "Terminé", "Annulé", "En pause"]

logger = logging.getLogger(__name__)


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
    remembered. Failures raise ``SiteRequestError``. Construction
    raises ``ValueError`` when *url* is not an absolute http(s)
    page URL with a host and a non-empty path, without userinfo,
    whitespace, dot segments, query or fragment, or when
    *languages* contains a value that is not a ``Lang``. The
    collection arguments are copied, so later mutation of the
    caller's lists/sets does not change the catalogue (and the
    reverse).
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

        self.url, self.site_url, segments = _validated_page_url(url, "Catalogue")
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

    async def page(self) -> str:
        """Return the catalogue page HTML, fetching and caching it once.

        Raises ``SiteRequestError`` on failure; a definitive failure
        is remembered and re-raised on later calls.
        """
        if self._page is not None:
            return self._page
        if self._page_error is not None:
            raise self._page_error
        async with self._page_lock:
            # Re-check under the lock: a concurrent caller may have
            # fetched the page (or definitively failed) while we waited,
            # so only the first caller issues a GET.
            if self._page is not None:
                return self._page
            if self._page_error is not None:
                raise self._page_error
            return await self._fetch_page()

    async def _fetch_page(self) -> str:
        # Errors raised by get_with_retries are transient (transport
        # failures and 5xx after retries): never remember them, so a
        # later call re-issues a GET and can recover.
        response = await get_with_retries(
            self.client, self.url, sleep=self._sleep, follow_redirects=True
        )

        if response.is_error or is_redirect_status(response):
            error = error_for_response(response)
            # Only definitive failures are remembered; transient
            # statuses re-issue a GET on the next call.
            if is_definitive_failure(response.status_code):
                self._page_error = error
            raise error

        self._page = response.text
        return self._page

    async def seasons(self) -> list[Season]:
        """Return the seasons linked from the catalogue page."""
        page = remove_some_js_comments(string=await self.page())
        # Locate calls on the masked view (a fake panneauAnime in a
        # // comment or a string is blanked there); read the real
        # name/link from the comment-free view at the same offset.
        clean, masked = _page_js_views(page)

        seasons: list[Season] = []
        for located in re.finditer(r"panneauAnime\(", masked):
            match = re.match(
                r'panneauAnime\("(.+?)", *"(.+?)(?:vostfr|vf)"\);?',
                clean[located.start() :],
            )
            if match is None:
                continue
            name, link = match.group(1), match.group(2)
            segments = link.removesuffix("/").split("/")
            try:
                if any(char in link for char in ":\\?#") or any(
                    segment == "" or _decoded_traversal(segment) is not None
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
                    _safe_url(link),
                    _safe_url(self.url),
                )
        return seasons

    async def _info_values(self) -> dict[str, list[str]]:
        values: dict[str, list[str]] = {}
        page = await self.page()
        info_blocks = re.findall(
            r"""<dl\b[^>]*class=["'][^"']*\boe-infos\b[^"']*["'][^>]*>(.*?)</dl\s*>""",
            page,
            re.IGNORECASE | re.DOTALL,
        )
        for block in info_blocks:
            for label, value in re.findall(
                r"<dt\b[^>]*>(.*?)</dt\s*>\s*<dd\b[^>]*>(.*?)</dd\s*>",
                block,
                re.IGNORECASE | re.DOTALL,
            ):
                clean_label = clean_html(label).casefold()
                values.setdefault(clean_label, []).append(clean_html(value))
        return values

    async def _info_text(self, label: str) -> str | None:
        values = (await self._info_values()).get(label, [])
        return values[0] if values else None

    async def _info_int(self, labels: tuple[str, ...], pattern: str) -> int | None:
        info = await self._info_values()
        for label in labels:
            for value in info.get(label, []):
                match = re.search(pattern, value)
                if match:
                    parsed = _bounded_int(match.group(0))
                    if parsed is not None:
                        return parsed
        return None

    async def _page_text(self, pattern: str, flags: int = 0) -> str:
        match = re.search(pattern, await self.page(), flags)
        return clean_html(match.group(1)) if match else ""

    async def news(self) -> str:
        """Return the catalogue's news line, or "" when absent."""
        return await self._page_text(r"Actualité.+?>(.+?)<")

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
        return await self._page_text(
            r"Correspondance\s*:.*?</strong>\s*(.*?)</span>",
            re.IGNORECASE | re.DOTALL,
        )

    async def synopsis(self) -> str:
        """Return the synopsis text, or "" when absent."""
        return await self._page_text(
            r"<p\b[^>]*id=[\"'][^\"']*\bsynopsisText\b[^\"']*[\"'][^>]*>(.*?)</p\s*>",
            re.IGNORECASE | re.DOTALL,
        )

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
        return f"{self.name}{' - '.join(names)} {' '.join(flags[lang] for lang in self.languages if lang != 'VOSTFR')}".rstrip()

    def __repr__(self) -> str:
        return f"Catalogue({self.url!r}, {self.name!r})"

    def __str__(self) -> str:
        return self.fancy_name

    def __eq__(self, value: object) -> bool:
        if not isinstance(value, Catalogue):
            return False
        return self.url == value.url

    def __hash__(self) -> int:
        # __eq__ compares URLs only, so the hash must too.
        return hash(self.url)
