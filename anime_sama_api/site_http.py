"""Resilient GET helper shared by site resolution and catalogue fetches."""

import asyncio
import functools
import re
import tomllib
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from importlib import metadata
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from urllib.parse import urldefrag, urljoin, urlsplit, urlunsplit

import httpx

from .utils import canonical_host

_BACKOFF_DELAYS = (0.5, 1.0, 2.0)
_RETRYABLE_STATUSES = (408, 429)
_RETRY_AFTER_MAX_DELAY = 30.0
# Site pages and API payloads are HTML/JSON far below this; the cap
# only stops a hostile or broken response from being loaded whole
# into memory by every fetch in the seam. Bodies are decoded in
# _READ_CHUNK_BYTES pieces and the cap is checked before a piece is
# kept, so refusing an oversized gzip/deflate body peaks near the
# cap plus one piece, however large it decompresses to.
_MAX_RESPONSE_BODY_BYTES = 10 * 1024 * 1024
_READ_CHUNK_BYTES = 65536
# Real servers apply one encoding layer, rarely two. The cap
# refuses a hostile Content-Encoding header naming thousands of
# layers before a decompressor is built for each of them.
_MAX_ENCODING_LAYERS = 5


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


class RedirectRefusedError(SiteRequestError):
    """A redirect chain refused before issuing the offending request.

    Raised by :func:`get_without_downgrade` for an https->http
    downgrade to a known https host and for redirect loops/overlong
    chains. ``find_site_url`` maps it to ``None``; the page fetches
    let it propagate as the ``SiteRequestError`` it subclasses.
    """


def _request_or_none(
    source: httpx.HTTPError | httpx.Response,
) -> httpx.Request | None:
    """Return the attached request, or None when httpx has not set one."""
    try:
        return source.request
    except (RuntimeError, AttributeError):
        return None


def _closed_client_error(url: str) -> SiteRequestError:
    """The clear error for a fetch on a closed (shared) client."""
    return SiteRequestError(
        f"Request to {safe_url(url)} failed: the HTTP client "
        "is closed. Keep the owning AnimeSama/Catalogue open "
        "while using objects that share its client, or create "
        "a new one."
    )


class OwnedClientMixin:
    """Client lifecycle shared by owners of internally created clients.

    Owners assign ``client`` and ``_owns_client`` in ``__init__``
    (building the client with :func:`make_internal_client` when none
    is injected). Only an owned client is closed; a client injected
    by the caller is never closed by the library. Children built
    from an owner (a ``Catalogue`` from ``AnimeSama.search()``, a
    ``Season`` from ``Catalogue.seasons()``) share the owner's
    client without owning it: closing the owner closes that shared
    client, and a later fetch through a child raises
    :class:`SiteRequestError` (converted in :func:`get_with_retries`,
    the seam every child fetch goes through) instead of httpx's raw
    ``RuntimeError``.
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
    """Return True for every status from 300 to 399 inclusive.

    Exactly ``httpx.Response.is_redirect``'s range, with or without a
    Location header — wider than ``has_redirect_location`` (only
    301/302/303/307/308 with a Location): a residual 3xx such as a
    300, a 304, or a 302 without Location is still not a usable page,
    so consumption paths treat every 3xx as an error — its body is
    never a page.
    """
    return 300 <= response.status_code < 400


def is_definitive_failure(status_code: int) -> bool:
    """Return True for failures retrying cannot fix: 4xx except 408/429.

    408 (Request Timeout) and 429 (Too Many Requests) are transient,
    as are 5xx responses, transport failures, and residual 3xx
    responses; only definitive failures may be remembered.
    """
    return 400 <= status_code < 500 and status_code not in _RETRYABLE_STATUSES


def safe_netloc(hostname: str | None, port: int | None) -> str:
    # Hostname/port only: raw netloc userinfo must not reach logs/cache.
    if hostname is None:
        return ""
    host = f"[{hostname}]" if ":" in hostname else hostname
    return host if port is None else f"{host}:{port}"


def safe_url(url: object) -> str:
    """URL safe for error messages and logs.

    Userinfo, query and fragment are stripped: each may carry a
    secret (password, lien.php?j= token). Path segments are
    kept, so a token carried in a signed URL path stays visible:
    it cannot be told apart from the diagnostic player path.
    The netloc is rebuilt from hostname/port only, via
    urlunsplit. A URL that cannot
    be parsed at all (malformed IPv6 Location, bad port) becomes
    a placeholder instead of raising while reporting an error.
    """
    try:
        parts = urlsplit(str(url))
        netloc = safe_netloc(parts.hostname, parts.port)
    except ValueError:
        return "<invalid URL>"
    return urlunsplit(parts._replace(netloc=netloc, query="", fragment=""))


_URL_IN_TEXT_RE = re.compile(
    r"https?:[^\s'\"<>]+|//[^\s'\"<>]+|(?<!\w)www\.[^\s'\"<>]+",
    re.IGNORECASE,
)
# What may precede a bare ``www.`` host inside its token and still be
# part of the URL: userinfo, hostname labels before the ``www`` label
# (``a.www.``, ``user@a.www.``) and a dash before the host
# (``user@-www.``). Anything else stays outside the redacted URL.
_WWW_PREFIX_RE = re.compile(r"(?:[^\s'\"<>@/]+@)?(?:[\w-]+\.)*-?")


def redact_urls(text: str) -> str:
    """Return *text* with every embedded URL's secrets stripped.

    For free-form messages (yt-dlp ``DownloadError.msg``) that embed a
    player URL anywhere in the sentence: userinfo, query and fragment
    are stripped, the rest of the message is preserved; path
    segments are kept (see ``safe_url``). The canonical ``//`` form
    goes through ``safe_url``; looser forms -- a scheme without
    ``//`` (``https:host/...``, ``https:/host/...``), extra slashes
    and a bare ``www.`` host -- are stripped textually so their
    written shape survives. ``www`` as a later hostname label
    (``a.www.host/...``) or after a dash (``-www.host/...``) is the
    same bare host, userinfo included; ``www`` glued to a word
    character (``xwww.host``) is an ordinary word and stays
    untouched. Trailing sentence punctuation and enclosing
    brackets are kept outside the redacted URL.
    """

    def replace(url: str) -> str:
        end = len(url)
        while end > 0 and url[end - 1] in ").,;:!?]}`|":
            if end <= 6 and url[:end].lower() in {"http:", "https:"}:
                break
            end -= 1
        trimmed, trailing = url[:end], url[end:]
        scheme, sep, after_scheme = trimmed.partition(":")
        if sep and scheme.lower() in {"http", "https"}:
            prefix, rest = f"{scheme}:", after_scheme
        else:
            prefix, rest = "", trimmed
        slashes = len(rest) - len(rest.lstrip("/"))
        if slashes == 2:
            return safe_url(trimmed) + trailing
        authority_path = re.split(r"[?#]", rest[slashes:], maxsplit=1)[0]
        authority, slash, path = authority_path.partition("/")
        if "@" in authority:
            authority = authority.rsplit("@", 1)[1]
        return f"{prefix}{'/' * slashes}{authority}{slash}{path}{trailing}"

    parts: list[str] = []
    pos = 0
    for match in _URL_IN_TEXT_RE.finditer(text):
        start = match.start()
        if match.group()[:4].lower() == "www.":
            # Expand over a userinfo/labels prefix inside the token so
            # it is stripped or kept as part of the host, not left
            # behind: ``user@a.www.host``, ``a.www.host@evil``.
            token_start = start
            while (
                token_start > pos
                and not text[token_start - 1].isspace()
                and text[token_start - 1] not in "'\"<>()[]{}`|"
            ):
                token_start -= 1
            prefix = text[token_start:start]
            if (
                prefix
                and ("@" in prefix or prefix.endswith("."))
                and _WWW_PREFIX_RE.fullmatch(prefix)
            ):
                start = token_start
        parts.append(text[pos:start])
        parts.append(replace(text[start : match.end()]))
        pos = match.end()
    parts.append(text[pos:])
    return "".join(parts)


def error_for_response(response: httpx.Response) -> SiteRequestError:
    """Build the clear error for a returned error or redirect status."""
    request = _request_or_none(response)
    target = f"Request to {safe_url(request.url)}" if request is not None else "Request"
    if is_redirect_status(response):
        location = response.headers.get("location")
        if location:
            message = (
                f"{target} returned status {response.status_code} with a "
                f"Location header pointing to {safe_url(location)}, which cannot be "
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
    detail = redact_urls(str(error)).strip()
    if not detail:
        # Some transport errors stringify to ""; the class name still
        # tells the user what happened (e.g. a ReadTimeout).
        detail = type(error).__name__
    return detail


class _BoundedInflater:
    """One gzip/deflate layer decoded in bounded pieces.

    httpx's decoders expand a whole raw chunk at once, so neither
    ``aiter_bytes()`` nor its ``chunk_size`` (which only slices after
    decoding) bounds decompression memory. ``zlib``'s ``max_length``
    does: each piece yielded here is at most ``_READ_CHUNK_BYTES``.
    The stream must also end exactly: a truncated body and trailing
    bytes after the stream end are refused, while chained gzip
    members decode as one body.
    """

    def __init__(self, encoding: str) -> None:
        self._encoding = encoding
        self._first_attempt = True
        self._ended = False
        self._decompressor = self._new_decompressor()

    def _new_decompressor(self) -> Any:
        return zlib.decompressobj(
            zlib.MAX_WBITS | 16 if self._encoding == "gzip" else zlib.MAX_WBITS
        )

    def feed(self, data: bytes) -> Iterator[bytes]:
        while True:
            if self._ended:
                if not data:
                    return
                if self._encoding != "gzip":
                    raise httpx.DecodingError(
                        f"trailing data after {self._encoding} response body"
                    )
                # A gzip body may chain members (RFC 1952); the
                # next member starts where the previous one ended.
                self._decompressor = self._new_decompressor()
                self._ended = False
            try:
                chunk = self._decompressor.decompress(data, _READ_CHUNK_BYTES)
            except zlib.error as exc:
                if self._encoding == "deflate" and self._first_attempt:
                    # Some servers send raw deflate under the deflate
                    # name; httpx retries without the zlib wrapper.
                    self._first_attempt = False
                    self._decompressor = zlib.decompressobj(-zlib.MAX_WBITS)
                    continue
                raise httpx.DecodingError(str(exc)) from exc
            self._first_attempt = False
            if chunk:
                yield chunk
            if self._decompressor.eof:
                # unused_data is what followed the stream end: the
                # next gzip member, or trailing bytes the loop above
                # refuses for deflate. It must not be re-fed to the
                # ended decompressor (unconsumed_tail aliases it
                # when the last piece filled the output bound).
                self._ended = True
                data = self._decompressor.unused_data
                if not data:
                    return
                continue
            data = self._decompressor.unconsumed_tail
            if not data and len(chunk) < _READ_CHUNK_BYTES:
                return

    def flush(self) -> Iterator[bytes]:
        while True:
            try:
                chunk = self._decompressor.flush(_READ_CHUNK_BYTES)
            except zlib.error as exc:
                raise httpx.DecodingError(str(exc)) from exc
            if chunk:
                yield chunk
            if len(chunk) < _READ_CHUNK_BYTES:
                break
        if not (self._ended or self._decompressor.eof):
            raise httpx.DecodingError(f"truncated {self._encoding} response body")
        if self._decompressor.unused_data:
            raise httpx.DecodingError(
                f"trailing data after {self._encoding} response body"
            )


def _feed_pieces(
    inflater: _BoundedInflater, pieces: Iterator[bytes]
) -> Iterator[bytes]:
    for piece in pieces:
        yield from inflater.feed(piece)


def _through_inflaters(
    inflaters: list[_BoundedInflater], data: bytes
) -> Iterator[bytes]:
    # Iterative chaining, pieces pulled lazily through each layer:
    # no recursion per layer, and the caller's cap still stops the
    # stream before a bomb is expanded whole.
    pieces: Iterator[bytes] = iter((data,)) if data else iter(())
    for inflater in inflaters:
        pieces = _feed_pieces(inflater, pieces)
    yield from pieces


def _flush_inflaters(inflaters: list[_BoundedInflater]) -> Iterator[bytes]:
    for index, inflater in enumerate(inflaters):
        for piece in inflater.flush():
            yield from _through_inflaters(inflaters[index + 1 :], piece)


async def _decoded_chunks(response: httpx.Response) -> AsyncIterator[bytes]:
    """Yield *response*'s decoded body in bounded pieces.

    gzip/deflate (the encodings httpx advertises with the declared
    dependencies, identity included) go through
    :class:`_BoundedInflater` so decompression memory is bounded by
    the piece size. Any other encoding keeps httpx's own decoder,
    sliced to the same piece size; those decoders are optional httpx
    extras, not dependencies of this package.
    """
    if response.is_stream_consumed:
        # Already read (httpx decoded it eagerly, e.g. a test double
        # built with content=...): slice what is already in memory.
        content = response.content
        for start in range(0, len(content), _READ_CHUNK_BYTES):
            yield content[start : start + _READ_CHUNK_BYTES]
        return
    encodings = [
        value.strip().lower()
        for value in response.headers.get_list("content-encoding", split_commas=True)
    ]
    layers = [encoding for encoding in encodings if encoding != "identity"]
    if len(layers) > _MAX_ENCODING_LAYERS:
        raise httpx.DecodingError(
            f"too many Content-Encoding layers ({len(layers)}); "
            f"refusing to decode more than {_MAX_ENCODING_LAYERS}"
        )
    if any(encoding not in {"gzip", "deflate"} for encoding in layers):
        async for chunk in response.aiter_bytes(chunk_size=_READ_CHUNK_BYTES):
            yield chunk
        return
    # Decode in reverse order of application, like httpx's MultiDecoder.
    inflaters = [_BoundedInflater(encoding) for encoding in reversed(layers)]
    async for raw in response.aiter_raw(chunk_size=_READ_CHUNK_BYTES):
        for chunk in _through_inflaters(inflaters, raw):
            yield chunk
    for chunk in _flush_inflaters(inflaters):
        yield chunk


async def _read_capped(response: httpx.Response, url: str) -> httpx.Response:
    """Read *response*'s body up to the cap; return a detached response.

    Streaming stops as soon as the decoded body exceeds
    ``_MAX_RESPONSE_BODY_BYTES``: a :class:`SiteRequestError` naming
    the cap is raised instead of returning a truncated page callers
    would parse as if it were whole. The detached response carries
    status, headers (minus the now-stale length/encoding), request
    and extensions, so ``text``/``json``/``url`` behave as before.
    """
    chunks: list[bytes] = []
    total = 0
    async for chunk in _decoded_chunks(response):
        if total + len(chunk) > _MAX_RESPONSE_BODY_BYTES:
            error = SiteRequestError(
                f"Request to {safe_url(url)} returned a response body "
                f"larger than {_MAX_RESPONSE_BODY_BYTES} bytes; "
                "refusing to load it.",
                request=_request_or_none(response),
            )
            error.status_code = response.status_code
            raise error
        total += len(chunk)
        chunks.append(chunk)
    headers = httpx.Headers(response.headers)
    headers.pop("content-length", None)
    headers.pop("content-encoding", None)
    return httpx.Response(
        response.status_code,
        headers=headers,
        content=b"".join(chunks),
        request=_request_or_none(response),
        extensions=response.extensions,
    )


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
    retries are exhausted on a 5xx or a transport error. A closed
    client -- the shared parent one closed by its owner, or closed
    mid-flight between attempts -- raises :class:`SiteRequestError`
    too, never httpx's raw ``RuntimeError``; any other
    ``RuntimeError`` propagates unmasked. A redirect
    loop and any non-transport ``httpx.HTTPError`` fail immediately,
    without retries: they do not heal between attempts.
    Bodies are streamed and capped at 10 MiB decoded
    (``_MAX_RESPONSE_BODY_BYTES``): a larger body raises
    :class:`SiteRequestError` without retry, and the body of a
    response that will be retried is never read at all.
    """
    if attempts < 1:
        raise ValueError(f"attempts must be at least 1, got {attempts}.")
    # getattr: duck-typed client doubles without is_closed are
    # treated as open; their stream() still goes through the guard.
    if getattr(client, "is_closed", False):
        raise _closed_client_error(url)
    # httpx reads timeout=None as "no timeout"; the client's own
    # timeout/policy are spelled USE_CLIENT_DEFAULT. Its type is a
    # private httpx API, so it stays unannotated here.
    effective_timeout = httpx.USE_CLIENT_DEFAULT if timeout is None else timeout
    effective_follow_redirects = (
        httpx.USE_CLIENT_DEFAULT if follow_redirects is None else follow_redirects
    )
    last_error: httpx.TransportError | None = None
    last_status: int | None = None
    last_request: httpx.Request | None = None
    for attempt in range(attempts):
        delay: float | None = None
        try:
            async with client.stream(
                "GET",
                url,
                params=params,
                headers=headers,
                timeout=effective_timeout,
                follow_redirects=effective_follow_redirects,
            ) as response:
                if response.status_code in _RETRYABLE_STATUSES and (
                    attempt < attempts - 1
                ):
                    delay = _retry_delay(
                        response, attempt, now() if now is not None else None
                    )
                elif response.status_code < 500:
                    return await _read_capped(response, url)
                else:
                    last_status = response.status_code
                    last_request = _request_or_none(response)
                    last_error = None
                    if attempt < attempts - 1:
                        delay = _backoff_delay(attempt)
        except SiteRequestError:
            raise
        except RuntimeError as exc:
            # Closed between the pre-check and the send (or during
            # the retry sleep): convert httpx's closed-client error
            # only, mask no other RuntimeError.
            if "client has been closed" not in str(exc):
                raise
            raise _closed_client_error(url) from exc
        except httpx.TooManyRedirects as exc:
            request = _request_or_none(exc)
            last_url = (
                f" (last at {safe_url(request.url)})" if request is not None else ""
            )
            raise SiteRequestError(
                f"Request to {safe_url(url)} hit a redirect loop{last_url}; "
                "the site may have moved, so re-resolve its URL with "
                "find_site_url.",
                request=request,
            ) from exc
        except httpx.TransportError as exc:
            last_error = exc
            last_status = None
            if attempt < attempts - 1:
                delay = _backoff_delay(attempt)
        except httpx.HTTPError as exc:
            raise SiteRequestError(
                f"Request to {safe_url(url)} failed ({_error_detail(exc)}); "
                "please try again later.",
                request=_request_or_none(exc),
            ) from exc
        if delay is not None:
            await sleep(delay)
    if last_status is not None:
        error = SiteRequestError(
            f"Request to {safe_url(url)} failed with status {last_status} "
            f"after {attempts} attempts; please try again later.",
            request=last_request,
        )
        error.status_code = last_status
        raise error
    raise SiteRequestError(
        f"Request to {safe_url(url)} failed after {attempts} attempts "
        f"({_error_detail(last_error) if last_error is not None else 'unknown error'}); "
        "please try again later.",
        request=_request_or_none(last_error) if last_error is not None else None,
    ) from last_error


def host_key(url: str) -> str | None:
    # Compare hosts as DNS sees them, through the one canonical
    # spelling (see utils.canonical_host): case, a trailing root
    # dot and IDNA spelling must not disguise the same host, and a
    # manifestly invalid host matches nothing.
    try:
        hostname = urlsplit(url).hostname
    except ValueError:
        return None
    return canonical_host(hostname)


def is_http_downgrade(url: str, https_hosts: set[str]) -> bool:
    # An http target on a host already reached over https would send
    # the next request (cookies/token) in cleartext; a cross-host
    # http target is a new origin, not a downgrade of a known https
    # host.
    try:
        scheme = urlsplit(url).scheme.lower()
    except ValueError:
        return False
    return scheme == "http" and host_key(url) in https_hosts


def _downgrade_refusal(url: str) -> RedirectRefusedError:
    return RedirectRefusedError(
        "Refusing https->http downgrade redirect to "
        f"{safe_url(url)}; the site may have moved, so "
        "re-resolve its URL with find_site_url."
    )


def _redirect_loop_refusal(url: str, last: str) -> RedirectRefusedError:
    return RedirectRefusedError(
        f"Request to {safe_url(url)} hit a redirect loop "
        f"(last at {safe_url(last)}); the site may have moved, so "
        "re-resolve its URL with find_site_url."
    )


async def get_without_downgrade(
    client: httpx.AsyncClient,
    url: str,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    params: Mapping[str, Any] | None = None,
    https_hosts: set[str] | None = None,
) -> httpx.Response:
    """GET *url*, following redirects one hop at a time.

    httpx would follow an https->http redirect to the same host
    before the caller could refuse it, so redirects are followed
    manually (``follow_redirects=False`` per hop, whatever the
    client's own policy) and a downgrade -- an http target on a host
    already reached over https in this chain, including one laundered
    through another host, or the initial URL itself when
    *https_hosts* already knows its host -- raises
    :class:`RedirectRefusedError` before any cleartext request is
    issued. A cross-host http target is a new origin: it is followed
    and its final URL adopted by the caller, like ``find_site_url``.
    Redirect cycles and chains past 20 followed hops (the httpx
    default) raise the same error instead of looping. *params* apply
    to the first request only, as with httpx redirect following.
    *https_hosts*, when given, collects every host reached over
    https across calls, so a later call cannot downgrade it either.
    Retries (:func:`get_with_retries`) apply per hop.
    """
    hosts = https_hosts if https_hosts is not None else set()
    visited = {url}
    current = url
    current_params = params
    for _ in range(21):
        if is_http_downgrade(current, hosts):
            raise _downgrade_refusal(current)
        try:
            scheme = urlsplit(current).scheme.lower()
        except ValueError:
            scheme = ""
        if scheme == "https":
            host = host_key(current)
            if host is not None:
                hosts.add(host)
        response = await get_with_retries(
            client,
            current,
            params=current_params,
            follow_redirects=False,
            sleep=sleep,
        )
        # Only the statuses httpx itself would follow, and only with
        # a Location: a residual 3xx (300, 304, a 302 without
        # Location) is returned for the caller's own error handling,
        # never followed and never a page.
        if response.status_code not in (301, 302, 303, 307, 308) or (
            "location" not in response.headers
        ):
            return response
        target = urldefrag(urljoin(current, response.headers["location"]))[0]
        # Checked here too, not only at the top of the next pass, so
        # a downgrade on the last allowed hop is still reported as a
        # downgrade rather than as an overlong chain.
        if is_http_downgrade(target, hosts):
            raise _downgrade_refusal(target)
        if target in visited:
            raise _redirect_loop_refusal(url, target)
        visited.add(target)
        current = target
        current_params = None
    raise _redirect_loop_refusal(url, current)
