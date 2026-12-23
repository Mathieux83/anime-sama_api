"""Resilient GET helper shared by site resolution and catalogue fetches."""

import asyncio
import functools
import re
import tomllib
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from importlib import metadata
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from urllib.parse import urlsplit, urlunsplit

import httpx

_BACKOFF_DELAYS = (0.5, 1.0, 2.0)
_RETRYABLE_STATUSES = (408, 429)
_RETRY_AFTER_MAX_DELAY = 30.0


class SiteRequestError(httpx.HTTPError):
    """Raised when a site request fails.

    Exception contract: the site request paths — catalogue page
    fetches, search, and homepage sections (``new_episodes``) — raise
    this error on failure, and site URL resolution raises and catches
    it internally (``find_site_url`` reports failure as ``None``).
    Because it subclasses :class:`httpx.HTTPError`, existing
    ``except httpx.HTTPError`` handlers keep catching these failures.
    ``httpx.HTTPStatusError`` is no longer raised by the catalogue,
    search, or homepage paths (since 0.4.1.4).
    """

    status_code: int | None = None

    def __init__(self, message: str, *, request: httpx.Request | None = None) -> None:
        super().__init__(message)
        if request is not None:
            self.request = request


def _request_or_none(
    source: httpx.HTTPError | httpx.Response,
) -> httpx.Request | None:
    """Return the attached request, or None when httpx has not set one."""
    try:
        return source.request
    except (RuntimeError, AttributeError):
        return None


class OwnedClientMixin:
    """Client lifecycle shared by owners of internally created clients.

    Owners assign ``client`` and ``_owns_client`` in ``__init__``
    (building the client with :func:`make_internal_client` when none
    is injected). Only an owned client is closed; a client injected
    by the caller is never closed by the library.
    """

    client: httpx.AsyncClient
    _owns_client: bool

    def _init_client(self, client: httpx.AsyncClient | None) -> None:
        """Adopt ``client`` or create an owned internal one."""
        self._owns_client = client is None
        self.client = client if client is not None else make_internal_client()

    async def aclose(self) -> None:
        """Close the internally created client; injected clients stay open."""
        if self._owns_client:
            await self.client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()


@functools.lru_cache(maxsize=1)
def package_version() -> str:
    """Return the package version from its single source.

    Installed metadata (built from ``pyproject.toml``) wins. In a
    source checkout without installed metadata, ``pyproject.toml``
    next to the package is read directly, so a version bump only
    ever edits that one file. ``0+unknown`` is the documented last
    resort when neither is available.
    """
    try:
        return metadata.version("anime-sama-cli-api")
    except metadata.PackageNotFoundError:
        pass
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    try:
        with pyproject.open("rb") as handle:
            data = tomllib.load(handle)
        return str(data["project"]["version"])
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
        return "0+unknown"


def make_internal_client(
    *, timeout: float = 10.0, follow_redirects: bool = False
) -> httpx.AsyncClient:
    """Create a library-owned client with an identifying User-Agent.

    Owners that create their client through this helper must close it
    (see their ``aclose``); clients injected by callers are never
    closed by the library and keep their own headers and timeout.
    """
    return httpx.AsyncClient(
        headers={"User-Agent": f"anime-sama-cli-api/{package_version()}"},
        timeout=timeout,
        follow_redirects=follow_redirects,
    )


def is_redirect_status(response: httpx.Response) -> bool:
    """Return True for any 3xx status.

    Wider than ``httpx.Response.is_redirect`` (only 301/302/303/307/308
    with a Location header): a residual 3xx such as a 300 or a 302
    without Location is still not a usable page, so consumption paths
    treat every 3xx as an error — its body is never a page.
    """
    return 300 <= response.status_code < 400


def is_definitive_failure(status_code: int) -> bool:
    """Return True for failures retrying cannot fix: 4xx except 408/429.

    408 (Request Timeout) and 429 (Too Many Requests) are transient,
    as are 5xx responses, transport failures, and residual 3xx
    responses; only definitive failures may be remembered.
    """
    return 400 <= status_code < 500 and status_code not in _RETRYABLE_STATUSES


def _safe_url(url: object) -> str:
    """URL safe for error messages and logs.

    Userinfo, query and fragment are stripped: each may carry a
    secret (password, lien.php?j= token). The netloc is rebuilt
    from hostname/port only, via urlunsplit. A URL that cannot
    be parsed at all (malformed IPv6 Location, bad port) becomes
    a placeholder instead of raising while reporting an error.
    """
    try:
        parts = urlsplit(str(url))
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        return "<invalid URL>"
    if hostname is None:
        netloc = ""
    else:
        host = f"[{hostname}]" if ":" in hostname else hostname
        netloc = host if port is None else f"{host}:{port}"
    return urlunsplit(parts._replace(netloc=netloc, query="", fragment=""))


_URL_IN_TEXT_RE = re.compile(r"(?:https?:)?//[^\s'\"<>]+", re.IGNORECASE)


def _redact_urls(text: str) -> str:
    """Return *text* with every embedded URL passed through ``_safe_url``.

    For free-form messages (yt-dlp ``DownloadError.msg``) that embed a
    player URL anywhere in the sentence: userinfo, query and fragment
    are stripped, the rest of the message is preserved. Trailing
    sentence punctuation is kept outside the redacted URL.
    """

    def replace(match: re.Match[str]) -> str:
        url = match.group()
        trimmed = url.rstrip(").,;")
        return _safe_url(trimmed) + url[len(trimmed) :]

    return _URL_IN_TEXT_RE.sub(replace, text)


def error_for_response(response: httpx.Response) -> SiteRequestError:
    """Build the clear error for a returned error or redirect status."""
    request = _request_or_none(response)
    target = (
        f"Request to {_safe_url(request.url)}" if request is not None else "Request"
    )
    if is_redirect_status(response):
        location = response.headers.get("location")
        if location:
            message = (
                f"{target} returned status {response.status_code} with a "
                f"Location header pointing to {_safe_url(location)}, which cannot be "
                "used as a page; the site may have moved, so re-resolve "
                "its URL with find_site_url."
            )
        else:
            message = (
                f"{target} returned status {response.status_code} without "
                "a Location header, so it cannot be used as a page; the "
                "site may have moved, so re-resolve its URL with "
                "find_site_url."
            )
    elif is_definitive_failure(response.status_code):
        # Retrying cannot fix a definitive failure; do not suggest it.
        message = f"{target} failed with status {response.status_code}."
    else:
        message = (
            f"{target} failed with status {response.status_code}; "
            "please try again later."
        )
    error = SiteRequestError(message, request=request)
    error.status_code = response.status_code
    return error


def _retry_after_delay(
    response: httpx.Response, *, now: datetime | None = None
) -> float | None:
    """Parse Retry-After (whole seconds or HTTP date), clamped to [0, 30].

    Returns None when the header is absent or unparseable, so the
    caller falls back to the regular backoff.
    """
    value = response.headers.get("retry-after")
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    try:
        seconds = float(int(value))
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        seconds = (retry_at - (now or datetime.now(UTC))).total_seconds()
    return min(max(seconds, 0.0), _RETRY_AFTER_MAX_DELAY)


def _backoff_delay(attempt: int) -> float:
    return _BACKOFF_DELAYS[min(attempt, len(_BACKOFF_DELAYS) - 1)]


def _retry_delay(
    response: httpx.Response, attempt: int, now: datetime | None = None
) -> float:
    if response.status_code in _RETRYABLE_STATUSES:
        retry_after = _retry_after_delay(response, now=now)
        if retry_after is not None:
            return retry_after
    return _backoff_delay(attempt)


def _error_detail(error: httpx.HTTPError) -> str:
    detail = re.sub(r"\?[^\s'\"]*", "", str(error)).strip()  # drop any query (token)
    if not detail:
        # Some transport errors stringify to ""; the class name still
        # tells the user what happened (e.g. a ReadTimeout).
        detail = type(error).__name__
    return detail


async def get_with_retries(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float | None = 10.0,
    attempts: int = 3,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    follow_redirects: bool | None = None,
    now: Callable[[], datetime] | None = None,
) -> httpx.Response:
    """GET ``url``, retrying transient failures with backoff.

    Transient failures are transport errors (``httpx.TransportError``),
    5xx responses, and 408/429 responses. Between attempts the backoff
    delays (0.5 s, 1 s, 2 s) apply, except that a 408/429 carrying a
    valid ``Retry-After`` header (whole seconds or HTTP date) waits
    that long instead, clamped to [0, 30] seconds. ``timeout=None``
    keeps the client's own timeout; the default is an explicit 10 s.
    ``follow_redirects=None`` (the default) keeps the client's own
    policy.
    ``now`` supplies the clock for HTTP-date ``Retry-After`` values
    (defaults to the wall clock); tests inject a fixed clock.

    Returns the response for any status below 500 so callers keep
    their own 4xx handling; a 408/429 that exhausts the retries is
    returned the same way. Raises :class:`SiteRequestError` once the
    retries are exhausted on a 5xx or a transport error. A redirect
    loop and any non-transport ``httpx.HTTPError`` fail immediately,
    without retries: they do not heal between attempts.
    """
    if attempts < 1:
        raise ValueError(f"attempts must be at least 1, got {attempts}.")
    # httpx reads timeout=None as "no timeout"; the client's own
    # timeout/policy are spelled USE_CLIENT_DEFAULT. Its type is a
    # private httpx API, so it stays unannotated here.
    effective_timeout = httpx.USE_CLIENT_DEFAULT if timeout is None else timeout
    effective_follow_redirects = (
        httpx.USE_CLIENT_DEFAULT if follow_redirects is None else follow_redirects
    )
    last_error: httpx.TransportError | None = None
    last_response: httpx.Response | None = None
    for attempt in range(attempts):
        try:
            response = await client.get(
                url,
                params=params,
                headers=headers,
                timeout=effective_timeout,
                follow_redirects=effective_follow_redirects,
            )
        except httpx.TooManyRedirects as exc:
            request = _request_or_none(exc)
            last_url = (
                f" (last at {_safe_url(request.url)})" if request is not None else ""
            )
            raise SiteRequestError(
                f"Request to {_safe_url(url)} hit a redirect loop{last_url}; "
                "the site may have moved, so re-resolve its URL with "
                "find_site_url.",
                request=request,
            ) from exc
        except httpx.TransportError as exc:
            last_error = exc
            last_response = None
            if attempt < attempts - 1:
                await sleep(_backoff_delay(attempt))
        except httpx.HTTPError as exc:
            raise SiteRequestError(
                f"Request to {_safe_url(url)} failed ({_error_detail(exc)}); "
                "please try again later.",
                request=_request_or_none(exc),
            ) from exc
        else:
            if response.status_code in _RETRYABLE_STATUSES:
                if attempt == attempts - 1:
                    return response
                await sleep(
                    _retry_delay(response, attempt, now() if now is not None else None)
                )
            elif response.status_code < 500:
                return response
            else:
                last_response = response
                last_error = None
                if attempt < attempts - 1:
                    await sleep(_backoff_delay(attempt))
    if last_response is not None:
        raise SiteRequestError(
            f"Request to {_safe_url(url)} failed with status {last_response.status_code} "
            f"after {attempts} attempts; please try again later.",
            request=_request_or_none(last_response),
        )
    raise SiteRequestError(
        f"Request to {_safe_url(url)} failed after {attempts} attempts "
        f"({_error_detail(last_error) if last_error is not None else 'unknown error'}); "
        "please try again later.",
        request=_request_or_none(last_error) if last_error is not None else None,
    ) from last_error
