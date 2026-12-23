import asyncio
import json
import logging
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Generator, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, get_args
from urllib.parse import (
    ParseResult,
    SplitResult,
    urljoin,
    urlparse,
    urlunsplit,
)
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from httpx import AsyncClient, Response
from platformdirs import user_cache_dir

from .catalogue import Catalogue, Type
from .langs import Lang, flagid2lang, flags
from .site_http import (
    OwnedClientMixin,
    SiteRequestError,
    _safe_url,
    error_for_response,
    get_with_retries,
    is_redirect_status,
    make_internal_client,
)
from .utils import is_literal, parse_http_url

logger = logging.getLogger(__name__)

# Later search pages are fetched with bounded concurrency:
# firing every page at once invites HTTP 429s.
_SEARCH_PAGE_CONCURRENCY = 5


class _CatalogueCardParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict[str, Any]] = []
        self._card: dict[str, Any] | None = None
        self._div_depth = 0
        self._title_active = False
        self._title_text = ""
        self._badge_active = False
        self._badge_text = ""
        self._info_div_depth: int | None = None
        self._episode_active = False
        self._episode_captured = False
        self._episode_text = ""
        self._time_active = False
        self._time_text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()

        if tag == "div" and self._card is None and "as-carte" in classes:
            self._card = {
                "url": attributes.get("data-url") or "",
                "name": attributes.get("data-nom") or "",
                "image_url": attributes.get("data-img") or "",
                "types": [],
                "languages": [],
                "page_url": "",
                "episode_name": "",
                "raw_date": "",
            }
            self._div_depth = 1
            self._info_div_depth = None
            self._episode_captured = False
            return

        if self._card is None:
            return

        if tag == "div":
            self._div_depth += 1
            if "as-carte-info" in classes:
                self._info_div_depth = self._div_depth
        elif tag == "a" and "as-carte-lien" in classes:
            href = attributes.get("href") or ""
            if href and not self._card["page_url"]:
                self._card["page_url"] = href
        elif tag == "h3":
            self._title_active = True
            self._title_text = ""
        elif tag == "span":
            if any(name.startswith("as-badge") for name in classes):
                self._badge_active = True
                self._badge_text = ""
            elif "as-carte-temps" in classes:
                self._time_active = True
                self._time_text = ""
            elif (
                self._info_div_depth is not None
                and not classes
                and not self._episode_captured
            ):
                self._episode_active = True
                self._episode_text = ""
        elif tag == "img":
            language_name = (attributes.get("title") or "").strip().casefold()
            language_by_name = {
                language.casefold(): language for language in get_args(Lang)
            }
            language = language_by_name.get(language_name)
            if language is None:
                language = next(
                    (
                        value
                        for flag_id, value in flagid2lang.items()
                        if flag_id.casefold() == language_name
                    ),
                    None,
                )
            if language is not None and language not in self._card["languages"]:
                self._card["languages"].append(language)

    def handle_data(self, data: str) -> None:
        if self._title_active:
            self._title_text += data
        if self._badge_active:
            self._badge_text += data
        if self._episode_active:
            self._episode_text += data
        if self._time_active:
            self._time_text += data

    def handle_endtag(self, tag: str) -> None:
        if self._card is None:
            return

        if tag == "h3" and self._title_active:
            if self._title_text.strip():
                self._card["name"] = self._title_text.strip()
            self._title_active = False
        elif tag == "span" and self._badge_active:
            badge = self._badge_text.strip()
            if badge:
                self._card["types"].append(badge)
            self._badge_active = False
        elif tag == "span" and self._time_active:
            self._card["raw_date"] = self._time_text.strip()
            self._time_active = False
        elif tag == "span" and self._episode_active:
            self._card["episode_name"] = self._episode_text.strip()
            self._episode_active = False
            self._episode_captured = True
        elif tag == "div":
            if self._info_div_depth == self._div_depth:
                self._info_div_depth = None
            self._div_depth -= 1
            if self._div_depth == 0:
                if self._card["name"] and self._card["url"]:
                    self.cards.append(self._card)
                else:
                    logger.warning(
                        "Skipping catalogue card without a usable name or "
                        "link (name=%r, data-url=%r)",
                        self._card["name"] or None,
                        _safe_url(self._card["url"]) if self._card["url"] else None,
                    )
                self._card = None


def _paris_now() -> datetime:
    """Naive Europe/Paris wall-clock now (the homepage shows Paris times)."""
    try:
        return datetime.now(ZoneInfo("Europe/Paris")).replace(tzinfo=None)
    except ZoneInfoNotFoundError:  # tzdata may be absent on Windows
        return datetime.now()


# "Avant-hier" is kept as a defensive fallback alongside the legacy
# absolute formats below.
_RELATIVE_DAY_OFFSETS = {"aujourd'hui": 0, "hier": 1, "avant-hier": 2}
_RELATIVE_DATE_RE = re.compile(
    r"(Aujourd'hui|Hier|Avant-hier) · (\d{1,2}):(\d{2})", re.IGNORECASE
)
_SHORT_DATE_RE = re.compile(r"(\d{1,2})/(\d{1,2}) · (\d{1,2}):(\d{2})")


def _parse_release_datetime(raw_date: str, now: datetime) -> datetime | None:
    # The parser already decodes entities (convert_charrefs=True); unescape
    # again so this helper stays correct on raw text too.
    text = " ".join(unescape(raw_date).replace("’", "'").split())

    relative = _RELATIVE_DATE_RE.fullmatch(text)
    if relative:
        day_offset = _RELATIVE_DAY_OFFSETS[relative.group(1).casefold()]
        try:
            release_time = time(int(relative.group(2)), int(relative.group(3)))
        except ValueError:
            return None
        parsed = datetime.combine(now.date() - timedelta(days=day_offset), release_time)
        if parsed > now:
            parsed -= timedelta(days=1)
        return parsed

    try:
        return datetime.strptime(text, "%d/%m/%Y %H:%M")  # legacy format
    except ValueError:
        pass

    short = _SHORT_DATE_RE.fullmatch(text)  # defensive fallback
    if short:
        day, month, hour, minute = (int(group) for group in short.groups())
        try:
            parsed = datetime(now.year, month, day, hour, minute)
        except ValueError:
            return None
        if parsed > now:
            try:
                parsed = parsed.replace(year=now.year - 1)
            except ValueError:
                return None
        return parsed

    return None


class _AnchorParser(HTMLParser):
    """Collect (href, inner text) anchors in one linear pass.

    Replaces the ``<a ...>(.*?)</a>`` regex, quadratic on unclosed
    anchors (audit tour 3, finding 1). Inner text is plain
    (entities decoded, tags become a space) and capped: the only
    reader looks for a short provider label. A new ``<a>`` closes
    the previous one, as in HTML; a final unclosed anchor is
    dropped, as the regex dropped it.
    """

    _MAX_INNER = 1024

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.anchors: list[tuple[str, str]] = []
        self._href: str | None = None
        self._parts: list[str] = []
        self._inner_len = 0

    def _append(self, text: str) -> None:
        room = self._MAX_INNER - self._inner_len
        if room > 0:
            self._parts.append(text[:room])
            self._inner_len += min(len(text), room)

    def _finish(self) -> None:
        if self._href:
            inner = " ".join("".join(self._parts).split())
            self.anchors.append((self._href, inner))
        self._href = None
        self._parts = []
        self._inner_len = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._finish()
            self._href = dict(attrs).get("href") or None
        elif self._href is not None:
            self._append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._finish()
        elif self._href is not None:
            self._append(" ")

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._append(data)


def _anchors(text: str) -> list[tuple[str, str]]:
    parser = _AnchorParser()
    parser.feed(text)
    parser.close()
    return parser.anchors


_META_REFRESH_RE = re.compile(
    r"<meta\b[^>]*http-equiv\s*=\s*[\"']?refresh[\"']?[^>]*"
    r"content\s*=\s*[\"'][^\"']*?url\s*=\s*([^\"';\s]+)",
    re.IGNORECASE,
)
_JS_LOCATION_RE = re.compile(
    r"(?:location\.replace|location\.assign)\s*\(\s*[\"']([^\"']+)[\"']\s*\)"
    r"|location\.href\s*=\s*[\"']([^\"']+)[\"']",
    re.IGNORECASE,
)
_JS_URL_VAR_RE = re.compile(
    r"\bvar\s+\w+\s*=\s*[\"'](https?://[^\"']+)[\"']", re.IGNORECASE
)
_TRANSFER_HOST_RE = re.compile(
    r"(?:transfert vers|déménage sur|demenage sur|nouvelle adresse|new address)"
    r"\s+([a-z0-9.-]+\.[a-z]{2,})",
    re.IGNORECASE,
)


def _checked_types(values: Iterable[Any], url: str) -> list[Type]:
    def warn(value: Any) -> None:
        logger.warning(
            "Error while parsing '%s'. Please report this with URL: %s",
            value,
            _safe_url(url),
        )

    return [t for t in values if is_literal(t, Type, warn)]


def _origin(url: str) -> str | None:
    # Rebuild from hostname/port only: the netloc may carry userinfo,
    # which must never reach the returned origin or the on-disk cache.
    # A malformed IPv6 host or bad port yields None, not a raise.
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or hostname is None:
        return None
    host = f"[{hostname}]" if ":" in hostname else hostname
    netloc = host if port is None else f"{host}:{port}"
    return f"{parsed.scheme}://{netloc}/"


def _host_key(url: str) -> str | None:
    # Compare hosts as DNS sees them: case, a trailing root dot and
    # IDNA spelling must not disguise the same host.
    try:
        hostname = urlparse(url).hostname
    except ValueError:
        return None
    if hostname is None:
        return None
    hostname = hostname.rstrip(".")
    try:
        return hostname.encode("idna").decode("ascii")
    except UnicodeError:
        return hostname


def _is_http_downgrade(url: str, https_hosts: set[str]) -> bool:
    # An http target on a host already reached over https during this
    # resolution would send the next request (cookies/token) in
    # cleartext; a cross-host http target is a new origin, not a
    # downgrade of a known https host.
    try:
        scheme = urlparse(url).scheme
    except ValueError:
        return False
    return scheme == "http" and _host_key(url) in https_hosts


async def _get_without_downgrade(
    client: AsyncClient,
    url: str,
    sleep: Callable[[float], Awaitable[None]],
    https_hosts: set[str],
) -> Response | None:
    """GET *url*, following redirects one hop at a time.

    httpx would follow an https->http redirect to the same host before
    the caller could refuse it, so redirects are followed manually and
    a downgrade (see ``_is_http_downgrade``) returns None before any
    cleartext request is issued. Redirect loops and chains past the
    httpx default of 20 hops also return None. *https_hosts* collects
    every host reached over https, across calls, so a downgrade
    laundered through another host is still refused.
    """
    visited = {url}
    current = url
    for _ in range(21):
        try:
            scheme = urlparse(current).scheme
        except ValueError:
            scheme = ""
        if scheme == "https":
            host = _host_key(current)
            if host is not None:
                https_hosts.add(host)
        response = await get_with_retries(
            client, current, follow_redirects=False, sleep=sleep
        )
        if not response.is_redirect:
            return response
        target = urljoin(current, response.headers["location"])
        if _is_http_downgrade(target, https_hosts):
            logger.warning(
                "find_site_url: refusing https->http downgrade to %s",
                _safe_url(target),
            )
            return None
        if target in visited:
            logger.warning("find_site_url: redirect cycle at %s", _safe_url(target))
            return None
        visited.add(target)
        current = target
    logger.warning("find_site_url: too many redirects from %s", _safe_url(url))
    return None


def _is_transfer_page(text: str, url: str) -> bool:
    low = text.casefold()
    return (
        "transfert" in urlparse(url).path.casefold()
        or "transfert vers" in low
        or "déménage sur" in low
        or "demenage sur" in low
    )


def _is_maintenance_page(text: str) -> bool:
    low = text.casefold()
    return "maintenance" in low or "temporairement indisponible" in low


def _is_homepage(text: str, url: str) -> bool:
    low = text.casefold()
    # Catalogue links mean the homepage is serving, even if it mentions
    # maintenance (banner/news); maintenance is only checked by callers
    # when this is not the homepage.
    return (
        "anime-sama" in low
        and "/catalogue/" in low
        and not _is_transfer_page(text, url)
    )


def _next_url(response) -> str | None:
    text = response.text
    current_url = str(response.url)

    # 1. Provider page: the "Accéder à Anime-Sama" link.
    anchors = _anchors(text)
    for href, inner in anchors:
        cleaned = inner.casefold()
        if "anime-sama" in cleaned and ("accéder" in cleaned or "acceder" in cleaned):
            return urljoin(current_url, href)

    # 2. HTML meta refresh interstitial.
    meta = _META_REFRESH_RE.search(text)
    if meta:
        return urljoin(current_url, unescape(meta.group(1)))

    # 3. JS transfer page (e.g. .to/transfert/ -> .tv). This is a 200 page,
    #    not an HTTP redirect, so follow_redirects alone cannot cross it.
    #    The browser version also moves localStorage lists; an API client
    #    only needs the destination origin.
    if _is_transfer_page(text, current_url):
        current_host = urlparse(current_url).netloc
        for candidate in _JS_URL_VAR_RE.findall(text):
            if urlparse(candidate).netloc != current_host:
                return candidate
        host = _TRANSFER_HOST_RE.search(text)
        if host:
            return f"https://{host.group(1)}/"

    # 4. Plain JS redirect.
    js = _JS_LOCATION_RE.search(text)
    if js:
        return urljoin(current_url, js.group(1) or js.group(2))

    # 5. Last resort on a transfer page: a link to another anime-sama host.
    if _is_transfer_page(text, current_url):
        current_host = urlparse(current_url).netloc
        for href, _inner in anchors:
            candidate = urljoin(current_url, href)
            parsed = urlparse(candidate)
            if parsed.netloc != current_host and "anime-sama" in parsed.netloc:
                return candidate

    return None


async def _resolve_site_url_via_provider(
    client: AsyncClient,
    provider_url: str,
    sleep: Callable[[float], Awaitable[None]],
    https_hosts: set[str],
) -> tuple[str | None, bool]:
    """Follow the provider chain; return (origin, maintenance_seen)."""
    visited: set[str] = set()
    url = provider_url
    for _ in range(6):
        if url in visited:
            logger.warning("find_site_url: redirect cycle at %s", _safe_url(url))
            return None, False
        visited.add(url)
        try:
            response = await _get_without_downgrade(client, url, sleep, https_hosts)
        except SiteRequestError as exc:
            logger.warning("find_site_url: cannot reach %s (%s)", _safe_url(url), exc)
            return None, False
        if response is None:
            return None, False
        if response.is_error or response.is_redirect:
            return None, False

        final_url = str(response.url)
        if final_url != url:
            if final_url in visited:
                logger.warning(
                    "find_site_url: redirect cycle at %s", _safe_url(final_url)
                )
                return None, False
            visited.add(final_url)

        if _is_homepage(response.text, final_url):
            return _origin(final_url), False
        if _is_maintenance_page(response.text):
            return None, True

        next_url = _next_url(response)
        if not next_url:
            return None, False
        # The fragment only carries browser localStorage data on the
        # transfer page; the API never needs it.
        next_url = next_url.split("#", 1)[0]
        if _is_http_downgrade(next_url, https_hosts):
            logger.warning(
                "find_site_url: refusing https->http downgrade to %s",
                _safe_url(next_url),
            )
            return None, False
        if next_url == final_url:
            return None, False
        url = next_url
    logger.warning("find_site_url: too many hops from %s", _safe_url(provider_url))
    return None, False


def _site_url_cache_path(cache_path: str | Path | None) -> Path:
    if cache_path is not None:
        return Path(cache_path)
    return Path(user_cache_dir("anime-sama_api")) / "last_site_url.json"


def _read_cached_site_url(cache_path: Path) -> str | None:
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    url = data.get("url")
    if not isinstance(url, str):
        return None
    return _origin(url)


def _write_site_url_cache(cache_path: Path, origin: str) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "url": origin,
            "resolved_at": datetime.now(UTC).isoformat(),
        }
        data = json.dumps(payload).encode("utf-8")
        while True:
            # Unique tmp + exclusive creation, refusing a planted
            # symlink: writing the cache directly would follow a
            # symlink planted at last_site_url.json onto its
            # target, while os.replace replaces the symlink itself.
            tmp = cache_path.with_name(f"{cache_path.name}.{os.urandom(8).hex()}.tmp")
            if tmp.is_symlink():
                continue
            try:
                with tmp.open("xb") as handle:
                    handle.write(data)
            except FileExistsError:
                continue
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            break
        try:
            os.replace(tmp, cache_path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    except OSError as exc:
        logger.warning("find_site_url: cannot write cache %s (%s)", cache_path, exc)


async def _validated_cached_site_url(
    client: AsyncClient,
    cache_path: Path,
    sleep: Callable[[float], Awaitable[None]],
    https_hosts: set[str],
) -> str | None:
    cached = _read_cached_site_url(cache_path)
    if cached is None:
        return None
    try:
        response = await _get_without_downgrade(client, cached, sleep, https_hosts)
    except SiteRequestError as exc:
        logger.warning(
            "find_site_url: cached URL %s unreachable (%s)",
            _safe_url(cached),
            exc,
        )
        return None
    if response is None:
        # Downgrade refused: the cached https origin stays on disk,
        # never overwritten with the http one.
        return None
    if response.is_error or response.is_redirect:
        return None
    final_url = str(response.url)
    if _is_homepage(response.text, final_url):
        origin = _origin(final_url)
        if origin is not None:
            # Always rewrite: a cache written before URL redaction may
            # still hold userinfo on disk even when the origin matches.
            _write_site_url_cache(cache_path, origin)
        return origin
    logger.warning(
        "find_site_url: cached URL %s is no longer the homepage",
        _safe_url(cached),
    )
    return None


async def find_site_url(
    client: AsyncClient | None = None,
    provider_url: str = "https://anime-sama.pw/",
    *,
    cache_path: str | Path | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> str | None:
    """Resolve the current Anime-Sama site URL through the provider.

    Follows the provider page (crossing transfer pages) to the live
    origin and caches it; when the provider chain fails, the cached
    URL is revalidated against the homepage before use. An
    https->http downgrade to a host already reached over https is
    refused on both paths, before any cleartext request, so neither
    the returned origin nor the cache downgrades a known https host.
    Returns None when the site is in maintenance or no URL can be
    resolved.
    """
    owned_client = client is None
    client = client if client is not None else make_internal_client()
    try:
        https_hosts: set[str] = set()
        origin, maintenance = await _resolve_site_url_via_provider(
            client, provider_url, sleep, https_hosts
        )
        if maintenance:
            return None
        if origin is not None:
            _write_site_url_cache(_site_url_cache_path(cache_path), origin)
            return origin
        return await _validated_cached_site_url(
            client, _site_url_cache_path(cache_path), sleep, https_hosts
        )
    finally:
        if owned_client:
            await client.aclose()


@dataclass(frozen=True)
class EpisodeRelease:
    page_url: str
    image_url: str
    series_name: str
    types: tuple[Type, ...]
    language: Lang
    episode_name: str
    timestamp: datetime

    @property
    def fancy_name(self) -> str:
        return (
            f"{self.series_name} - {self.episode_name} {flags.get(self.language, '')}"
        ).rstrip()


def _origin_key(
    parts: ParseResult | SplitResult,
) -> tuple[str, str | None, int | None] | None:
    """Origin identity: scheme, hostname and effective port.

    An explicit default port (``:443``/``:80``) is the same origin
    as no port; an invalid port yields ``None``, which matches no
    site origin, so the card is skipped instead of crashing.
    """
    try:
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if port is None:
        port = {"http": 80, "https": 443}.get(scheme)
    return (scheme, parts.hostname, port)


def _resolve_card_url(site_url: str, raw_url: str) -> str:
    """Resolve a card URL, keeping any *site_url* path prefix.

    A root-relative card URL (``/catalogue/...``) is re-prefixed
    with the site path prefix unless it already carries it;
    absolute and other relative URLs resolve as ``urljoin`` does.
    """
    prefix = urlparse(site_url).path.rstrip("/")
    if prefix and raw_url.startswith("/") and not raw_url.startswith("//"):
        path = urlparse(raw_url).path
        if path != prefix and not path.startswith(prefix + "/"):
            raw_url = prefix + raw_url
    return urljoin(site_url, raw_url)


def _resolved_image_url(site_url: str, raw_image_url: str) -> str | None:
    """Resolve a card image against *site_url*, or None when invalid.

    Images are served cross-origin by the real site
    (raw.githubusercontent.com): public http(s) is required,
    same-origin is not. A missing image stays "".
    """
    if not raw_image_url:
        return ""
    try:
        image_url = _resolve_card_url(site_url, raw_image_url)
    except ValueError:
        return None
    return image_url if parse_http_url(image_url) is not None else None


class AnimeSama(OwnedClientMixin):
    """Client for one Anime-Sama site origin (see ``find_site_url``).

    Offers catalogue search and listing plus homepage new-episode
    releases. Request failures raise ``SiteRequestError``; search
    pages beyond the first are skipped with a warning instead.
    Catalogues returned by search share this object's HTTP client:
    closing this ``AnimeSama`` (``aclose()`` or leaving its async
    context) closes that client, and a later fetch through such a
    catalogue raises ``SiteRequestError``. A client injected by the
    caller is never closed by the library.
    Construction raises ``ValueError`` when *site_url* is not an
    absolute http(s) URL with a host, without userinfo, whitespace,
    dot segments, query or fragment (see ``parse_http_url``); a
    path prefix is kept and a trailing slash ensured.
    """

    def __init__(
        self,
        site_url: str,
        client: AsyncClient | None = None,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        parts = parse_http_url(site_url)
        if parts is None or parts.query or parts.fragment:
            raise ValueError(
                f"Invalid AnimeSama site URL {_safe_url(site_url)!r}: "
                "expected an absolute http(s) URL with a host, without "
                "userinfo, dot segments, query or fragment, e.g. "
                "'https://example.test/'."
            )
        self.site_url = site_url if site_url.endswith("/") else site_url + "/"
        self._init_client(client)
        self._sleep = sleep

    def _card_base_url(self, response: Response, *, site_root: bool = False) -> str:
        """Base URL for resolving cards served by *response*.

        The final response URL after redirects, so a domain
        migration resolves relative cards on the new origin. With
        *site_root* (search), the base is that final origin plus
        the site path prefix: search card URLs are site-root
        relative (``catalogue/<slug>/``), so resolving them
        against the final ``.../catalogue/?search=...`` URL itself
        would double the ``catalogue/`` segment. It falls back to
        the site URL when the final URL is unavailable (a response
        without a request), is not a valid http(s) URL, or is an
        https->http downgrade to the site host: cards then keep
        resolving on the https site origin instead of adopting the
        cleartext one.
        """
        try:
            final_url = str(response.url)
        except RuntimeError:
            return self.site_url
        final = parse_http_url(final_url)
        if final is None:
            return self.site_url
        https_hosts: set[str] = set()
        if urlparse(self.site_url).scheme == "https":
            host = _host_key(self.site_url)
            if host is not None:
                https_hosts.add(host)
        if _is_http_downgrade(final_url, https_hosts):
            return self.site_url
        if site_root:
            prefix = urlparse(self.site_url).path or "/"
            return f"{final.scheme}://{final.netloc}{prefix}"
        return final_url

    def _catalogues_from(self, response: Response) -> list[Catalogue]:
        base_url = self._card_base_url(response, site_root=True)
        if base_url == self.site_url:
            # Nothing adopted: keep the plain one-argument call, so
            # subclasses overriding that form keep working.
            return list(self._yield_catalogues_from(response.text))
        return list(self._yield_catalogues_from_base(response.text, base_url))

    async def _get_homepage_section(
        self, section_name: str, how_many: int = 1
    ) -> tuple[str, str]:
        homepage = await get_with_retries(
            self.client, self.site_url, sleep=self._sleep, follow_redirects=True
        )

        if homepage.is_error or is_redirect_status(homepage):
            raise error_for_response(homepage)

        base_url = self._card_base_url(homepage)
        sections = homepage.text.split("<!--")
        for index, section in enumerate(sections):
            comment_end_pos = section.find("-->")
            if section_name in section[:comment_end_pos]:
                section_html = "<!--" + "<!--".join(sections[index : index + how_many])
                return section_html, base_url

        return "", base_url

    def _yield_catalogues_from(self, html: str) -> Generator[Catalogue]:
        yield from self._yield_catalogues_from_base(html, self.site_url)

    def _yield_catalogues_from_base(self, html: str, base: str) -> Generator[Catalogue]:
        parser = _CatalogueCardParser()
        parser.feed(html)
        site = urlparse(self.site_url)
        # Relative cards resolve against the base (the final
        # response URL, site-root form for search); an absolute
        # card on either the site origin or the base origin is
        # same-site, anything else is not. Origin identity keeps
        # the effective port, and root-relative cards keep the
        # base path prefix.
        allowed_origins = {_origin_key(site), _origin_key(urlparse(base))}
        for card in parser.cards:
            try:
                url = _resolve_card_url(base, card["url"])
                parsed = urlparse(url)
            except ValueError:
                logger.warning(
                    "search: skipping invalid card %r", _safe_url(card["url"])
                )
                continue
            if _origin_key(parsed) not in allowed_origins:
                logger.warning("search: skipping cross-origin card %r", _safe_url(url))
                continue

            image_url = _resolved_image_url(base, card["image_url"])
            if image_url is None:
                logger.warning(
                    "search: skipping card with invalid image URL %r",
                    _safe_url(card["image_url"]),
                )
                continue

            card_types = set(_checked_types(card["types"], url))
            try:
                catalogue = Catalogue(
                    url=url,
                    name=card["name"],
                    types=card_types,
                    languages=set(card["languages"]),
                    image_url=image_url,
                    client=self.client,
                    sleep=self._sleep,
                )
            except ValueError:
                logger.warning(
                    "search: skipping invalid card %r", _safe_url(card["url"])
                )
                continue
            yield catalogue

    def _yield_release_episodes_from(
        self,
        html: str,
        now: datetime | None = None,
        base_url: str | None = None,
    ) -> Generator[EpisodeRelease]:
        reference = now if now is not None else _paris_now()
        parser = _CatalogueCardParser()
        parser.feed(html)
        base = base_url or self.site_url
        site = urlparse(self.site_url)
        allowed_origins = {_origin_key(site), _origin_key(urlparse(base))}

        for card in parser.cards:
            page_href = card["page_url"]
            episode_name = card["episode_name"]
            languages = card["languages"]
            timestamp = (
                _parse_release_datetime(card["raw_date"], reference)
                if card["raw_date"]
                else None
            )
            if (
                not page_href
                or not episode_name
                or timestamp is None
                or len(languages) != 1
            ):
                logger.warning(
                    "new_episodes: skipping unreadable homepage card '%s'",
                    card["name"] or _safe_url(page_href) or "?",
                )
                continue

            try:
                page_url = _resolve_card_url(base, page_href)
            except ValueError:
                logger.warning(
                    "new_episodes: skipping invalid homepage card %r",
                    _safe_url(page_href),
                )
                continue
            page_parts = parse_http_url(page_url)
            if page_parts is None or _origin_key(page_parts) not in allowed_origins:
                logger.warning(
                    "new_episodes: skipping invalid or cross-origin page URL %r",
                    _safe_url(page_url),
                )
                continue
            # Strip query and fragment: tracking parameters would
            # pollute the episode link and make the RSS guid
            # (page_url#language#episode) unstable, a fragment
            # would make it ambiguous.
            page_url = urlunsplit(page_parts._replace(query="", fragment=""))
            image_url = _resolved_image_url(base, card["image_url"])
            if image_url is None:
                logger.warning(
                    "new_episodes: skipping card with invalid image URL %r",
                    _safe_url(card["image_url"]),
                )
                continue

            raw_types = card["types"] or ["Anime"]
            types_checked = tuple(_checked_types(raw_types, page_url))

            yield EpisodeRelease(
                page_url=page_url,
                image_url=image_url,
                series_name=card["name"],
                types=types_checked,
                language=languages[0],
                episode_name=episode_name,
                timestamp=timestamp,
            )

    async def _fetch_search_page(self, query: str, page: int | None = None) -> Response:
        params: dict[str, str | int] = {"search": query}
        if page is not None:
            params["page"] = page

        response = await get_with_retries(
            self.client,
            f"{self.site_url}catalogue/",
            params=params,
            sleep=self._sleep,
            follow_redirects=True,
        )
        if response.is_error or is_redirect_status(response):
            raise error_for_response(response)
        return response

    async def _fetch_later_search_page(self, query: str, page: int) -> Response | None:
        try:
            return await self._fetch_search_page(query, page)
        except SiteRequestError as exc:
            logger.warning("search: skipping page %s (%s)", page, exc)
            return None

    class _PaginationLinkParser(HTMLParser):
        """Collect page numbers from links inside the pagination block only.

        The site wraps pagination links in ``#list_pagination``; a
        ``page=`` anywhere else (script, card, footer link) is not
        pagination and must never size the fetch fan-out.
        """

        _VOID_TAGS = frozenset(
            {
                "area",
                "base",
                "br",
                "col",
                "embed",
                "hr",
                "img",
                "input",
                "link",
                "meta",
                "source",
                "track",
                "wbr",
            }
        )

        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.pages: list[int] = []
            # (tag, opens the pagination block) for each open element,
            # plus tag -> open positions and the open-block count, so
            # end tags and anchor checks stay O(1) amortized instead
            # of rescanning the whole stack (audit tour 3, finding 1).
            self._stack: list[tuple[str, bool]] = []
            self._positions: dict[str, list[int]] = {}
            self._block_depth = 0

        def handle_starttag(
            self, tag: str, attrs: list[tuple[str, str | None]]
        ) -> None:
            attributes = dict(attrs)
            marker = " ".join(
                attributes.get(name) or "" for name in ("id", "class", "aria-label")
            ).lower()
            opens_block = "pagination" in marker
            if tag == "a" and (opens_block or self._block_depth):
                match = re.search(r"(?:^|[?&])page=(\d+)", attributes.get("href") or "")
                if match:
                    digits = match.group(1).lstrip("0")
                    if len(digits) > 9:
                        logger.warning("search: ignoring oversized pagination page")
                    else:
                        self.pages.append(int(digits or "0"))
            if tag not in self._VOID_TAGS:
                self._positions.setdefault(tag, []).append(len(self._stack))
                self._stack.append((tag, opens_block))
                self._block_depth += opens_block

        def handle_endtag(self, tag: str) -> None:
            positions = self._positions.get(tag)
            if not positions:
                return
            index = positions[-1]
            while len(self._stack) > index:
                popped_tag, opens_block = self._stack.pop()
                self._positions[popped_tag].pop()
                self._block_depth -= opens_block

    @staticmethod
    def _last_search_page(html: str) -> int:
        """Last result page, from pagination-block links only, capped.

        The real catalogue spans well under a hundred pages; the cap
        keeps a hostile or broken pagination block from turning into
        an unbounded number of fetch tasks.
        """
        max_pages = 500
        parser = AnimeSama._PaginationLinkParser()
        parser.feed(html)
        parser.close()
        last_page = max(parser.pages, default=1)
        if last_page > max_pages:
            logger.warning(
                "search: pagination claims %s pages, capping at %s",
                last_page,
                max_pages,
            )
            return max_pages
        return last_page

    async def _search_catalogues(
        self, query: str, *, concurrent: bool
    ) -> AsyncIterator[list[Catalogue]]:
        """Shared ``search``/``search_iter`` core: one list per page.

        First-page errors propagate; later pages are fetched
        concurrently in page order when *concurrent*, else lazily
        as consumed. Rate-limited later pages are skipped either
        way (see ``_fetch_later_search_page``).
        """
        response = await self._fetch_search_page(query)
        last_page = self._last_search_page(response.text)
        if not concurrent:
            yield self._catalogues_from(response)
            for number in range(2, last_page + 1):
                page_response = await self._fetch_later_search_page(query, number)
                if page_response is not None:
                    yield self._catalogues_from(page_response)
            return
        # Bounded sliding window (audit tour 3, finding 7): at most
        # _SEARCH_PAGE_CONCURRENCY later pages are in flight or
        # buffered at once, instead of gathering every response
        # (500 pages x 10 MiB body cap) before the first yield.
        # Pages are yielded in order as soon as their turn comes;
        # consuming one lets the next page into the window.
        pending: dict[int, asyncio.Task[Response | None]] = {}
        next_page = 2

        def fill_window() -> None:
            nonlocal next_page
            while len(pending) < _SEARCH_PAGE_CONCURRENCY and next_page <= last_page:
                pending[next_page] = asyncio.create_task(
                    self._fetch_later_search_page(query, next_page)
                )
                next_page += 1

        fill_window()
        try:
            first_page = self._catalogues_from(response)
            del response
            yield first_page
            for page in range(2, last_page + 1):
                page_response = await pending.pop(page)
                fill_window()
                if page_response is not None:
                    catalogues = self._catalogues_from(page_response)
                    del page_response
                    yield catalogues
        finally:
            # Consumer closed/cancelled or a page raised: cancel the
            # in-flight window and wait for it to unwind so no fetch
            # outlives the search.
            for task in pending.values():
                task.cancel()
            if pending:
                await asyncio.gather(*pending.values(), return_exceptions=True)

    async def search(self, query: str) -> list[Catalogue]:
        """Search catalogues matching *query* across every result page."""
        return [
            catalogue
            async for page in self._search_catalogues(query, concurrent=True)
            for catalogue in page
        ]

    async def search_iter(self, query: str) -> AsyncIterator[Catalogue]:
        """Yield catalogues matching *query*, streaming page by page."""
        async for page in self._search_catalogues(query, concurrent=False):
            for catalogue in page:
                yield catalogue

    async def catalogues_iter(self) -> AsyncIterator[Catalogue]:
        """Yield every catalogue on the site, streaming page by page."""
        async for catalogue in self.search_iter(""):
            yield catalogue

    async def all_catalogues(self) -> list[Catalogue]:
        """Return every catalogue on the site as a list."""
        return await self.search("")

    async def new_episodes(self, now: datetime | None = None) -> list[EpisodeRelease]:
        """
        Return the new available episodes on anime-sama using the homepage sorted from oldest to newest.
        """
        section, base_url = await self._get_homepage_section("ajouts animes", 4)
        release_episodes = list(
            self._yield_release_episodes_from(section, now=now, base_url=base_url)
        )
        return release_episodes[::-1]
