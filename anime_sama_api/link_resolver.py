"""Resolve Anime-Sama ``lien:`` references through the link API.

JS/HTML extraction lives in ``js_views`` and page parsing in
``page_data``; their public names stay importable from here.
No JavaScript execution.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any
from urllib.parse import urljoin

import httpx

# LinkError is defined in js_views (the extraction raises it)
# and re-exported here as the same class object. Private
# helpers are not re-exported: underscore names belong to
# their own module, except _js_views, which white-box tests
# import from link_resolver.
from . import js_views as _js_views_module
from .js_views import LinkError
from .page_data import PageData, parse_page
from .site_http import (
    SiteRequestError,
    error_for_response,
    get_with_retries,
    get_without_downgrade,
    is_definitive_failure,
    is_redirect_status,
    make_internal_client,
    safe_url,
)
from .utils import parse_http_url

# Public JS/HTML helpers, re-exported for compatibility.
BddScriptParser = _js_views_module.BddScriptParser
extract_bdd_script = _js_views_module.extract_bdd_script
js_views = _js_views_module.js_views
page_js_views = _js_views_module.page_js_views
_js_views = _js_views_module._js_views

# Real lien IDs are short numbers; the bound (ASCII digits only)
# keeps a hostile page from pushing a giant identifier into the API
# URL. Server fields copied into error messages (erreur, Retry-After)
# are truncated for the same reason: logs stay readable.
_MAX_LIEN_IDENTIFIER_DIGITS = 20
_MAX_COPIED_FIELD_CHARS = 200


def bounded_field(value: object) -> str:
    """Return *value* as text, truncated to the copied-field cap."""
    text = str(value)
    if len(text) <= _MAX_COPIED_FIELD_CHARS:
        return text
    return text[:_MAX_COPIED_FIELD_CHARS] + "… [truncated]"


class RateLimitedError(LinkError):
    """Raised when the link API answers 429 (rate limited)."""


def validate_url(value: object) -> str:
    """Return *value* when it is a usable player URL, else LinkError.

    Applies the shared ``parse_http_url`` rules: absolute http(s)
    with a host, no userinfo, no whitespace/control/backslash, no
    ``.``/``..`` path segments, bracketed IPv6 only, valid port.
    Query and fragment stay allowed (player embeds carry tokens).
    A non-string value raises ``LinkError`` too.
    """
    if not isinstance(value, str):
        raise LinkError("API field u must be a string")
    if parse_http_url(value) is None:
        raise LinkError("Invalid player URL")
    return value


def _clean_page_url(url: object) -> str:
    """Return *url* as a page URL safe to adopt and to send as Referer.

    Userinfo, query and fragment are stripped (``safe_url``): a
    redirect target may carry a password or token there, and the
    adopted URL later builds the lien.php API URL and its Referer
    header, where neither may leak. Origin and path stay -- the API
    is resolved against the origin and the site checks the Referer
    page path. The stripped URL must still pass the shared
    ``parse_http_url`` rules (absolute http(s), host, valid port, no
    dot segments); anything else raises ``LinkError`` without echoing
    the raw URL, so callers commit nothing.
    """
    cleaned = safe_url(url)
    if parse_http_url(cleaned) is None:
        raise LinkError("Invalid page URL")
    return cleaned


class LinkResolver:
    """Resolve ``lien:`` references for one season page.

    Loads the page once (token and declared players), then
    answers each reference through the link API with caching,
    single-flight deduplication and one token refresh when
    the API reports the token expired.
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        page_url: str,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self.client = client
        self.page_url = page_url
        self.data: PageData | None = None
        self.cache: dict[tuple[str, str], str] = {}
        self._inflight: dict[tuple[str, str], asyncio.Task[str]] = {}
        self._refresh_lock = asyncio.Lock()
        self._sleep = sleep
        self._client_factory = client_factory

    def isolated(self) -> LinkResolver:
        """Return a resolver safe to use from another event loop.

        The clone carries the same ``page_url``, parsed page data and
        resolution cache (plain objects: ``load()`` replaces the page
        data rather than mutating it), but a fresh client built by
        ``client_factory`` — or by :func:`make_internal_client` when
        no factory was given — plus a fresh refresh lock. Nothing
        bound to the caller's event loop (connection pool, lock) is
        shared, so the clone can run in a worker loop without
        poisoning the original client.

        The caller owns the fresh client and must close it in the
        loop that used it, e.g. ``async with clone.client:``. A
        transport or headers injected into the original client are
        not carried over to the fresh one.
        """
        factory = self._client_factory or make_internal_client
        clone = LinkResolver(
            factory(),
            self.page_url,
            sleep=self._sleep,
            client_factory=self._client_factory,
        )
        clone.data = self.data
        clone.cache = dict(self.cache)
        return clone

    async def load(self) -> str:
        """Fetch and parse the season page; return its HTML.

        The cleaned final URL is adopted on success. On
        failure nothing is committed: page_url, data and
        cache keep describing the previous page.
        """
        # Hop-by-hop redirects: an https->http downgrade to a host
        # already reached over https is refused before any cleartext
        # request (see get_without_downgrade), so the lien.php token
        # never goes out over http; a cross-host http target is a
        # new origin, followed and adopted below.
        response = await get_without_downgrade(
            self.client, self.page_url, sleep=self._sleep
        )
        if response.status_code >= 400 or is_redirect_status(response):
            raise error_for_response(response)
        # Parse and validate before committing anything: a failed
        # parse or an unusable final URL must leave page_url, data
        # and cache describing the same old page, not a new URL
        # paired with the old token/cache. The adopted URL is
        # stripped of userinfo/query/fragment (see _clean_page_url).
        data = parse_page(response.text)
        self.page_url = _clean_page_url(response.url)
        self.data = data
        self.cache.clear()
        return response.text

    async def _ensure_data(self) -> PageData:
        if self.data is None:
            # Same lock as the token refresh in resolve(): concurrent
            # first uses share one load() instead of racing duplicate
            # page requests whose cache.clear() could wipe a cache
            # the first resolution just filled. The re-check inside
            # the lock lets waiters reuse the loaded data. Refresh
            # holds the lock while calling load() directly, never
            # _ensure_data, so sharing it cannot deadlock.
            async with self._refresh_lock:
                if self.data is None:
                    await self.load()
        if self.data is None:
            # load() either sets data or raises; this guard only
            # satisfies the type checker.
            raise LinkError("Page data unavailable")
        return self.data

    async def _fetch_api_response(self, identifier: str, token: str) -> httpx.Response:
        """Call the link API once through the seam (no seam retries).

        The resolver's own refresh/429 loop is the retry contract, so
        the seam runs with attempts=1: it only unifies the timeout and
        the error type. A 429 raises RateLimitedError immediately. A
        residual 3xx (redirects are not followed here) raises the
        seam's SiteRequestError via ``error_for_response`` -- Location
        redacted -- like every other path, instead of falling into
        the JSON parser; the resolver loop retries it, a 3xx not
        being a definitive failure.
        """
        # Base and Referer are the cleaned page URL even when the
        # resolver was built (or mutated) with a dirty one: no
        # userinfo/query/fragment reaches the API request.
        page_url = _clean_page_url(self.page_url)
        response = await get_with_retries(
            self.client,
            urljoin(page_url, "/api/lien.php"),
            params={"j": token, "l": identifier},
            headers={"Referer": page_url},
            attempts=1,
            follow_redirects=False,
            sleep=self._sleep,
        )
        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After")

            detail = (
                f"Retry-After received: {bounded_field(retry_after)}."
                if retry_after
                else "No Retry-After delay was provided by the server."
            )

            raise RateLimitedError(
                "Anime-Sama is currently rate limiting requests. " + detail
            )

        if response.status_code >= 400 or is_redirect_status(response):
            raise error_for_response(response)
        return response

    @staticmethod
    def _parse_api_payload(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except (ValueError, RecursionError) as exc:
            raise LinkError(
                "API did not return JSON (possibly a verification page)"
            ) from exc
        if not isinstance(payload, dict):
            raise LinkError("API response must be an object")
        return payload

    async def resolve(self, reference: str) -> str:
        """Return the player URL for *reference*.

        An empty reference stays empty and a direct URL is
        only validated; a ``lien:<id>`` reference goes
        through the link API (cached, single-flight, one
        token refresh on expire).
        """
        if not reference:
            return ""
        if not reference.startswith("lien:"):
            return validate_url(reference)
        identifier = reference[5:]
        if (
            len(identifier) > _MAX_LIEN_IDENTIFIER_DIGITS
            or not identifier.isascii()
            or not identifier.isdecimal()
        ):
            raise LinkError("Invalid lien ID")
        data = await self._ensure_data()
        key = (data.token, identifier)
        if key in self.cache:
            return self.cache[key]
        # Single-flight per (token, identifier): concurrent resolves
        # of the same lien share one API call (and its outcome,
        # failure included) instead of stampeding the API; distinct
        # identifiers still run in parallel. No await between the
        # cache check and registering the task, so exactly one
        # leader is created. A done entry (its cleanup callback may
        # not have run yet) is replaced, never reused.
        task = self._inflight.get(key)
        if task is None or task.done():
            task = asyncio.create_task(self._resolve_uncached(identifier))
            self._inflight[key] = task
            task.add_done_callback(partial(self._forget_inflight, key))
        # Shield: cancelling one waiter must not cancel the shared
        # resolution for the others.
        return await asyncio.shield(task)

    def _forget_inflight(self, key: tuple[str, str], task: asyncio.Task[str]) -> None:
        if self._inflight.get(key) is task:
            del self._inflight[key]
        if not task.cancelled():
            # Mark retrieved: waiters still see the exception via
            # shield, but if every waiter was cancelled the failure
            # must not surface as an unretrieved-task warning.
            task.exception()

    async def _resolve_uncached(self, identifier: str) -> str:
        refreshed = False
        for attempt in range(3):
            data = await self._ensure_data()
            key = (data.token, identifier)
            if key in self.cache:
                return self.cache[key]
            try:
                response = await self._fetch_api_response(identifier, data.token)
                payload = self._parse_api_payload(response)
                if payload.get("u"):
                    value = validate_url(payload["u"])
                    self.cache[key] = value
                    return value
                error = payload.get("erreur", "missing u")
                if error == "expire" and not refreshed:
                    refreshed = True
                    async with self._refresh_lock:
                        if self.data is not None and self.data.token == key[0]:
                            await self.load()
                    continue
                if error in ("absent", "expire"):
                    raise LinkError("Terminal API error: " + str(error))
                if attempt == 2:
                    raise LinkError("API error: " + bounded_field(error))
            except LinkError:
                raise
            except SiteRequestError as exc:
                # A definitive failure (e.g. 404) cannot heal: no retry.
                if attempt == 2 or is_definitive_failure(exc.status_code or 0):
                    raise
            except Exception:
                if attempt == 2:
                    raise
            await self._sleep((1, 3)[min(attempt, 1)])
        raise LinkError("Resolution failed after token refresh")
