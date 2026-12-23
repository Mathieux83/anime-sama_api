"""Inline episode references and Anime-Sama link API. No JavaScript execution."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

import httpx

from .site_http import (
    SiteRequestError,
    error_for_response,
    get_with_retries,
    is_definitive_failure,
    is_redirect_status,
    make_internal_client,
)
from .utils import parse_http_url

# Real lien IDs are short numbers; the bound (ASCII digits only)
# keeps a hostile page from pushing a giant identifier into the API
# URL. Server fields copied into error messages (erreur, Retry-After)
# are truncated for the same reason: logs stay readable.
_MAX_LIEN_IDENTIFIER_DIGITS = 20
_MAX_COPIED_FIELD_CHARS = 200


def _bounded_field(value: object) -> str:
    """Return *value* as text, truncated to the copied-field cap."""
    text = str(value)
    if len(text) <= _MAX_COPIED_FIELD_CHARS:
        return text
    return text[:_MAX_COPIED_FIELD_CHARS] + "… [truncated]"


class LinkError(RuntimeError):
    pass


class BddScriptParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.active = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script":
            attributes = dict(attrs)
            self.active = attributes.get("data-source") == "bdd"

    def handle_data(self, data: str) -> None:
        if self.active:
            self.parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script":
            self.active = False


def extract_bdd_script(html: str) -> str:
    parser = BddScriptParser()
    parser.feed(html)

    source = "\n".join(parser.parts)

    if not source.strip():
        raise LinkError('Script <script data-source="bdd"> not found.')

    return source


class RateLimitedError(LinkError):
    pass


@dataclass
class PageData:
    token: str
    players: dict[int, list[str]]
    final_order: bool


def _strip_js_comments(source: str) -> str:
    """Blank out ``//`` and ``/* */`` comments, strings left intact.

    Comment characters become spaces (newlines kept), so offsets and
    ASI line breaks survive: a fake ``var epsN`` inside a comment is
    no longer parsed as a declaration, while ``//`` inside a quoted
    URL is preserved. An unterminated block comment is invalid JS.
    """
    out = list(source)
    i = 0
    quote: str | None = None
    while i < len(source):
        char = source[i]
        if quote is not None:
            if char == "\\":
                i += 2
                continue
            if char == quote:
                quote = None
            i += 1
            continue
        if char in "\"'`":
            quote = char
            i += 1
            continue
        if source.startswith("//", i):
            end = source.find("\n", i)
            end = len(source) if end == -1 else end
            out[i:end] = " " * (end - i)
            i = end
            continue
        if source.startswith("/*", i):
            end = source.find("*/", i + 2)
            if end == -1:
                raise LinkError("Unterminated comment in bdd script")
            end += 2
            out[i:end] = ["\n" if c == "\n" else " " for c in source[i:end]]
            i = end
            continue
        i += 1
    return "".join(out)


def parse_page(html: str) -> PageData:
    source = _strip_js_comments(extract_bdd_script(html))
    token_match = re.search(
        r"(?:\b(?:var|let|const)\s+|,\s*)epsJeton\s*=\s*([\"'])(.*?)\1",
        source,
        re.DOTALL,
    )
    players: dict[int, list[str]] = {}
    decoder = json.JSONDecoder()
    # A declarator may also follow a comma: var eps1 = [...], eps2 = [...];
    declaration = re.compile(r"(?:\b(?:var|let|const)\s+|,\s*)eps(\d+)\s*=\s*")
    pos = 0
    while (match := declaration.search(source, pos)) is not None:
        digits = match[1].lstrip("0")
        if len(digits) > 9:
            raise LinkError("Invalid episode array")
        # raw_decode reads the JSON array itself, so ';' or ']' inside
        # a quoted URL no longer ends it early (the old [^;]*? regex
        # rejected such arrays). Only a statement terminator may
        # follow: ';', ',' (next declarator), a newline (ASI), '}' or EOF.
        try:
            values, end = decoder.raw_decode(source, match.end())
        except ValueError as exc:
            raise LinkError("Unsupported episode array syntax (expected JSON)") from exc
        rest = source[end:].lstrip(" \t\r")
        if rest and not rest.startswith((";", ",", "\n", "}")):
            raise LinkError("Unsupported episode array syntax (expected JSON)")
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise LinkError("Invalid episode array")
        players[int(digits or "0")] = values
        # Resume after the array so a ", epsN =" inside a quoted URL
        # is not mistaken for a comma declarator.
        pos = end
    if not players:
        raise LinkError(
            "No inline epsN arrays found; page unavailable or format changed"
        )
    needs_token = any(v.startswith("lien:") for a in players.values() for v in a)
    if needs_token and token_match is None:
        raise LinkError("epsJeton missing")
    # PageData.token is always a str: pages whose references are all
    # direct URLs legitimately carry no epsJeton.
    token: str = token_match[2] if token_match is not None else ""
    final = bool(re.search(r"\bepsOrdreFinal\s*=\s*true\b", source))
    return PageData(token, players, final)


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


class LinkResolver:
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
        self._refresh_lock = asyncio.Lock()
        self._sleep = sleep
        self._client_factory = client_factory

    def isolated(self) -> "LinkResolver":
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
        response = await get_with_retries(
            self.client, self.page_url, follow_redirects=True, sleep=self._sleep
        )
        if response.status_code >= 400 or is_redirect_status(response):
            raise error_for_response(response)
        self.page_url = str(response.url)
        self.data = parse_page(response.text)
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
        the error type. A 429 raises RateLimitedError immediately.
        """
        response = await get_with_retries(
            self.client,
            urljoin(self.page_url, "/api/lien.php"),
            params={"j": token, "l": identifier},
            headers={"Referer": self.page_url},
            attempts=1,
            follow_redirects=False,
            sleep=self._sleep,
        )
        if response.status_code == 429:
            retry_after = response.headers.get("Retry-After")

            detail = (
                f"Retry-After received: {_bounded_field(retry_after)}."
                if retry_after
                else "No Retry-After delay was provided by the server."
            )

            raise RateLimitedError(
                "Anime-Sama is currently rate limiting requests. " + detail
            )

        if response.status_code >= 400:
            raise error_for_response(response)
        return response

    @staticmethod
    def _parse_api_payload(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as exc:
            raise LinkError(
                "API did not return JSON (possibly a verification page)"
            ) from exc
        if not isinstance(payload, dict):
            raise LinkError("API response must be an object")
        return payload

    async def resolve(self, reference: str) -> str:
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
                    raise LinkError("API error: " + _bounded_field(error))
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
