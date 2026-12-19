"""Resilient GET helper shared by site resolution and catalogue fetches."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import httpx
from httpx._client import UseClientDefault

_BACKOFF_DELAYS = (0.5, 1.0, 2.0)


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
    except RuntimeError:
        return None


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
    return 400 <= status_code < 500 and status_code not in (408, 429)


def error_for_response(response: httpx.Response) -> SiteRequestError:
    """Build the clear error for a returned error or redirect status."""
    request = _request_or_none(response)
    target = f"Request to {request.url}" if request is not None else "Request"
    if is_redirect_status(response):
        location = response.headers.get("location")
        if location:
            message = (
                f"{target} returned status {response.status_code} with a "
                f"Location header pointing to {location}, which cannot be "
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
    return SiteRequestError(message, request=request)


async def get_with_retries(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: Mapping[str, Any] | None = None,
    timeout: float = 10.0,
    attempts: int = 3,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    follow_redirects: bool | UseClientDefault = httpx.USE_CLIENT_DEFAULT,
) -> httpx.Response:
    """GET ``url``, retrying transient failures (timeouts, 5xx) with backoff.

    The backoff delays (0.5 s, 1 s, 2 s) apply between attempts, so the
    default ``attempts=3`` sleeps 0.5 s then 1 s; the 2 s delay only
    applies from the fourth attempt on. ``follow_redirects`` defaults to
    the client's own policy. Returns the response for any status below
    500 so callers keep their own 4xx handling; raises
    :class:`SiteRequestError` once the retries are exhausted. A redirect
    loop raises immediately, without retries: it does not heal between
    attempts.
    """
    if attempts < 1:
        raise ValueError(f"attempts must be at least 1, got {attempts}.")
    last_error: httpx.HTTPError | None = None
    last_response: httpx.Response | None = None
    for attempt in range(attempts):
        try:
            response = await client.get(
                url,
                params=params,
                timeout=timeout,
                follow_redirects=follow_redirects,
            )
        except httpx.TooManyRedirects as exc:
            request = _request_or_none(exc)
            last_url = f" (last at {request.url})" if request is not None else ""
            raise SiteRequestError(
                f"Request to {url} hit a redirect loop{last_url}; "
                "the site may have moved, so re-resolve its URL with "
                "find_site_url.",
                request=request,
            ) from exc
        except httpx.HTTPError as exc:
            last_error = exc
            last_response = None
        else:
            if response.status_code < 500:
                return response
            last_response = response
            last_error = None
        if attempt < attempts - 1:
            await sleep(_BACKOFF_DELAYS[min(attempt, len(_BACKOFF_DELAYS) - 1)])
    if last_response is not None:
        raise SiteRequestError(
            f"Request to {url} failed with status {last_response.status_code} "
            f"after {attempts} attempts; please try again later.",
            request=_request_or_none(last_response),
        )
    detail = str(last_error).strip() if last_error is not None else ""
    if not detail and last_error is not None:
        # Some transport errors stringify to ""; the class name still
        # tells the user what happened (e.g. a ReadTimeout).
        detail = type(last_error).__name__
    raise SiteRequestError(
        f"Request to {url} failed after {attempts} attempts "
        f"({detail}); please try again later.",
        request=_request_or_none(last_error) if last_error is not None else None,
    ) from last_error
