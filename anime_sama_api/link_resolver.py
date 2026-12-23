"""Inline episode references and Anime-Sama link API. No JavaScript execution."""

import asyncio
import json
import re
from array import array
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

import httpx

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

# Real lien IDs are short numbers; the bound (ASCII digits only)
# keeps a hostile page from pushing a giant identifier into the API
# URL. Server fields copied into error messages (erreur, Retry-After)
# are truncated for the same reason: logs stay readable.
_MAX_LIEN_IDENTIFIER_DIGITS = 20
_MAX_COPIED_FIELD_CHARS = 200
# Episode/player caps: a trapped page inside the body cap could
# otherwise declare millions of refs, extrapolating to hundreds
# of MB of rows and a quadratic season merge. Real seasons are
# far below both bounds.
_MAX_EPISODES = 10_000
_MAX_REFS_PER_EPISODE = 64


def bounded_field(value: object) -> str:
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


_REGEX_KEYWORDS = {
    "await",
    "case",
    "delete",
    "do",
    "else",
    "instanceof",
    "in",
    "new",
    "return",
    "throw",
    "typeof",
    "void",
    "yield",
}


# Blanking is recorded as merged (start, end) spans in flat
# array("I") pairs (8 bytes per span), never as two list(source)
# copies: those held one 1-char str slot per character per view, and
# page_js_views nested them inside two more page-sized lists -- a
# 1 MiB page peaked near 35 MiB, extrapolating to ~335 MiB at the
# 10 MiB body cap. Spans arrive in increasing offset order (the
# tokenizer and the page scanner both move forward), so merging with
# the last span keeps template literals, blanked character by
# character, a single span. Views are rebuilt in 64 KiB chunks so
# even adversarial span density (a tiny string every few characters)
# retains only a bounded number of piece objects at a time.


def _add_span(spans: array[int], start: int, end: int) -> None:
    if end <= start:
        return
    if spans and spans[-1] >= start:
        spans[-1] = max(spans[-1], end)
    else:
        spans.extend((start, end))


def _blanked(source: str, spans: array[int]) -> str:
    """*source* with every span blanked to spaces, newlines kept."""
    if not spans:
        return source
    chunks: list[str] = []
    parts: list[str] = []
    parts_len = 0

    def push(piece: str) -> None:
        nonlocal parts_len
        if not piece:
            return
        parts.append(piece)
        parts_len += len(piece)
        if parts_len >= 65_536:
            chunks.append("".join(parts))
            parts.clear()
            parts_len = 0

    def push_source(start: int, end: int) -> None:
        while start < end:
            step = min(start + 65_536, end)
            push(source[start:step])
            start = step

    def push_blank(start: int, end: int) -> None:
        while start < end:
            newline = source.find("\n", start, end)
            stop = end if newline == -1 else newline
            while start < stop:
                step = min(start + 65_536, stop)
                push(" " * (step - start))
                start = step
            if newline == -1:
                break
            push("\n")
            start = newline + 1

    pos = 0
    for index in range(0, len(spans), 2):
        start, end = spans[index], spans[index + 1]
        push_source(pos, start)
        push_blank(start, end)
        pos = end
    push_source(pos, len(source))
    chunks.append("".join(parts))
    return "".join(chunks)


def _js_blank_spans(
    source: str, *, unterminated_comment_raises: bool = True
) -> tuple[array[int], array[int]]:
    """Return (comment-free, masked) blanking spans for JS *source*.

    A small tokenizer walks code, strings, template literals, regex
    literals and comments. Comments are blanked in both views
    (newlines kept, so ASI breaks and offsets survive); string,
    template and regex contents are blanked in the masked view only,
    delimiters kept. ``parse_page`` locates declarations on the masked
    view -- a fake ``var epsN``/``epsJeton`` inside a string, comment
    or regex is invisible there -- and reads the values from the
    comment-free view at the same offsets. An unterminated block
    comment is invalid JS: it raises, unless
    ``unterminated_comment_raises`` is false (whole-page scripts),
    where it blanks the rest of the source instead.
    """
    clean_spans: array[int] = array("I")
    masked_spans: array[int] = array("I")
    size = len(source)
    i = 0
    regex_allowed = True
    # True while only whitespace/comments precede on the current
    # line: a "-->" there is an HTML-like close comment (Annex B),
    # not the "--" + ">" operator pair.
    line_clean = True
    # Stack: "template" inside a template literal, or the brace depth
    # of a ${...} interpolation (code mode) as an int.
    stack: list[str | int] = []

    def blank(start: int, end: int, *, both: bool = False) -> None:
        _add_span(masked_spans, start, end)
        if both:
            _add_span(clean_spans, start, end)

    while i < size:
        char = source[i]
        if stack and stack[-1] == "template":
            line_clean = False
            if char == "\\":
                blank(i, min(i + 2, size))
                i += 2
            elif char == "`":
                stack.pop()
                regex_allowed = False
                i += 1
            elif source.startswith("${", i):
                stack.append(1)
                regex_allowed = True
                i += 2
            else:
                blank(i, i + 1)
                i += 1
            continue
        if char.isspace():
            if char in "\n\r":
                line_clean = True
            i += 1
            continue
        # "//", the JS HTML-like "<!--" (which does not wait for a
        # closing "-->"), and a line-start "-->" all comment to
        # end of line.
        if source.startswith(("//", "<!--"), i) or (
            line_clean and source.startswith("-->", i)
        ):
            end = source.find("\n", i)
            end = size if end == -1 else end
            blank(i, end, both=True)
            i = end
            continue
        if source.startswith("/*", i):
            end = source.find("*/", i + 2)
            if end == -1:
                if unterminated_comment_raises:
                    raise LinkError("Unterminated comment in bdd script")
                blank(i, size, both=True)
                break
            blank(i, end + 2, both=True)
            if source.find("\n", i, end) != -1 or (source.find("\r", i, end) != -1):
                line_clean = True
            i = end + 2
            continue
        line_clean = False
        if char in "\"'":
            j = i + 1
            while j < size:
                if source[j] == "\\":
                    j += 2
                    continue
                if source[j] in (char, "\n"):
                    break
                j += 1
            blank(i + 1, min(j, size))
            i = j + 1 if j < size and source[j] == char else j
            regex_allowed = False
            continue
        if char == "`":
            stack.append("template")
            i += 1
            continue
        if char == "/":
            if regex_allowed:
                j = i + 1
                class_start = -1
                closed = False
                while j < size and source[j] != "\n":
                    if source[j] == "\\":
                        j += 2
                        continue
                    if source[j] == "[" and class_start == -1:
                        class_start = j
                    elif (
                        source[j] == "]"
                        and class_start != -1
                        and j > class_start + 1
                        and not (
                            source[class_start + 1] == "^" and j == class_start + 2
                        )
                    ):
                        class_start = -1
                    elif source[j] == "/" and class_start == -1:
                        closed = True
                        break
                    j += 1
                if closed:
                    blank(i + 1, j)
                    j += 1
                    while j < size and source[j].isalpha():
                        j += 1
                    i = j
                    regex_allowed = False
                    continue
            i += 2 if source.startswith("/=", i) else 1
            regex_allowed = True
            continue
        if char.isalpha() or char in "_$":
            j = i + 1
            while j < size and (source[j].isalnum() or source[j] in "_$"):
                j += 1
            regex_allowed = source[i:j] in _REGEX_KEYWORDS
            i = j
            continue
        if char.isdigit() or (char == "." and i + 1 < size and source[i + 1].isdigit()):
            j = i + 1
            while j < size and (source[j].isalnum() or source[j] in "._"):
                j += 1
            i = j
            regex_allowed = False
            continue
        if source.startswith(("++", "--"), i):
            i += 2
            regex_allowed = False
            continue
        top = stack[-1] if stack else None
        if char in "{}" and isinstance(top, int):
            if char == "{":
                stack[-1] = top + 1
            elif top == 1:
                stack.pop()
                i += 1
                continue
            else:
                stack[-1] = top - 1
            i += 1
            regex_allowed = True
            continue
        i += 1
        regex_allowed = char not in ")]"
    return clean_spans, masked_spans


def _js_views(
    source: str, *, unterminated_comment_raises: bool = True
) -> tuple[str, str]:
    clean_spans, masked_spans = _js_blank_spans(
        source, unterminated_comment_raises=unterminated_comment_raises
    )
    clean = _blanked(source, clean_spans)
    del clean_spans
    return clean, _blanked(source, masked_spans)


# Linear HTML-context script extraction (tour 5 vague 2 point 3):
# searching ``<script\b`` anywhere read fake calls inside
# ``<script-foo>``, ``<textarea>``/``<style>``/``<title>`` raw text
# or another tag's quoted attribute as JavaScript, and a fake
# unterminated ``/*`` could swallow the real script after it, since
# ``</script-foo>`` never ended the fake span; symmetrically
# ``</script foo>`` did not close a real script, so following page
# text was read as JavaScript. The scanner below walks HTML
# context instead: a tag name is exact (only HTML whitespace, ``/``
# or ``>`` ends it, so ``script-foo``/``script.foo`` are custom
# elements whose children are still scanned), every tag end is
# quote-aware (attribute text is never markup), raw-text/RCDATA
# elements are skipped to their conforming end tag, and a script
# end tag may carry attributes or a trailing solidus, as in HTML
# tokenization. Every search advances past what it scanned -- tag
# names are only compared up to the longest special name -- so a
# trapped page stays linear and bounded.
_TAG_NAME_RE = re.compile(r"[^ \t\n\f\r/>]+")
_TAG_SPACE_RE = re.compile(r"[ \t\n\f\r]*")
_ATTR_NAME_RE = re.compile(r"[^\s/>=]+")
_UNQUOTED_VALUE_RE = re.compile(r"[^\s>]+")
_RAW_TEXT_ELEMENTS = frozenset(
    {"iframe", "noembed", "noframes", "style", "textarea", "title", "xmp"}
)
_END_TAG_RES = {
    name: re.compile(rf"</{name}(?=[ \t\n\f\r/>])", re.IGNORECASE)
    for name in _RAW_TEXT_ELEMENTS | {"script"}
}
# Longest name worth distinguishing ("plaintext"); longer names are
# ordinary elements and are never copied or lowercased whole.
_MAX_SPECIAL_TAG_NAME = len("plaintext")
_COMMENT_END_RE = re.compile(r"--!?>")


def _skip_tag_space(html: str, pos: int) -> int:
    match = _TAG_SPACE_RE.match(html, pos)
    return match.end() if match is not None else pos


def _tag_end(html: str, pos: int) -> int:
    """Index of the ``>`` ending a tag, or -1.

    *pos* is just past the tag name. Attributes are walked one by
    one so only a quote starting an attribute value (right after
    ``=``, spaces allowed) opens a quoted span: a ``>`` inside it
    -- or a whole fake ``panneauAnime``/``resetListe`` call --
    stays attribute text, while an apostrophe in an unquoted value
    (``data-x=don't``) opens nothing. Every step consumes input,
    so the scan stays linear; EOF or an unterminated quoted value
    means the tag never ends.
    """
    size = len(html)
    while pos < size:
        pos = _skip_tag_space(html, pos)
        if pos >= size:
            break
        char = html[pos]
        if char == ">":
            return pos
        if char == "/":
            pos += 1
            continue
        name = _ATTR_NAME_RE.match(html, pos)
        if name is None:  # a stray "=": consume it, keep moving
            pos += 1
            continue
        pos = _skip_tag_space(html, name.end())
        if pos >= size or html[pos] != "=":
            continue
        pos = _skip_tag_space(html, pos + 1)
        if pos >= size:
            break
        char = html[pos]
        if char in "\"'":
            end = html.find(char, pos + 1)
            if end == -1:
                return -1
            pos = end + 1
        elif char != ">":
            value = _UNQUOTED_VALUE_RE.match(html, pos)
            pos = value.end() if value is not None else pos + 1
        # char == ">": the loop top returns it.
    return -1


def _tag_name(html: str, pos: int) -> tuple[str, int]:
    """(lowercased name, index just past it) for a tag at *pos*.

    Names longer than any special element return ``""`` (ordinary
    element) without being copied: a trapped page can carry a
    megabyte-long tag name.
    """
    match = _TAG_NAME_RE.match(html, pos)
    if match is None:  # caller checked an ASCII letter; defensive
        return "", pos
    if match.end() - pos > _MAX_SPECIAL_TAG_NAME:
        return "", match.end()
    return html[pos : match.end()].lower(), match.end()


def _raw_text_end(html: str, pos: int, name: str) -> tuple[int, int]:
    """(content end, index past the end tag) of a raw-text element.

    Only a conforming end tag closes it: the exact name followed by
    HTML whitespace, ``/`` or ``>``, then a quote-aware tag end, so
    attributes (``</script foo="a>b">``) and a trailing solidus
    close it while ``</script-foo>`` is content. No conforming end
    tag -- or one that never ends -- reads to end of file, as an
    unterminated script did before. The candidate search and the
    single tag walk are disjoint from the caller's advance, so the
    scan stays linear even on repeated lookalike end tags.
    """
    candidate = _END_TAG_RES[name].search(html, pos)
    if candidate is None:
        return len(html), len(html)
    tag_end = _tag_end(html, candidate.end())
    if tag_end == -1:
        return len(html), len(html)
    return candidate.start(), tag_end + 1


def _is_ascii_letter(char: str) -> bool:
    return "a" <= char <= "z" or "A" <= char <= "Z"


def page_js_views(html: str) -> tuple[str, str]:
    """(comment-free, masked) JS views of a whole page, same length.

    Only real ``<script>`` contents are JavaScript: they go through
    ``_js_views`` (an unterminated block comment blanks that
    script's rest), everything else is blanked, newlines kept.
    Page text (``l'anime``, bare URLs) cannot open a string or
    comment hiding a call, and a fake call in a ``//`` comment or
    a string is invisible on the masked view; real arguments are
    read from the comment-free view at the same offsets. Fake
    calls inside raw-text elements, other tags' attributes,
    custom elements or HTML comments never reach the JS views.
    """
    clean_spans: array[int] = array("I")
    masked_spans: array[int] = array("I")
    size = len(html)
    pos = 0
    gap_start = 0
    while pos < size:
        lt = html.find("<", pos)
        if lt == -1:
            break
        pos = lt
        if html.startswith("<!--", pos):
            if html.startswith("<!-->", pos):
                pos += 5
                continue
            if html.startswith("<!--->", pos):
                pos += 6
                continue
            comment_end = _COMMENT_END_RE.search(html, pos + 4)
            if comment_end is None:  # unterminated: rest is comment
                break
            pos = comment_end.end()
            continue
        if pos + 1 >= size:
            break
        char = html[pos + 1]
        if char in "!?":  # doctype / bogus comment, to the first ">"
            end = html.find(">", pos + 2)
            if end == -1:
                break
            pos = end + 1
            continue
        if char == "/":
            if pos + 2 < size and _is_ascii_letter(html[pos + 2]):
                _, name_end = _tag_name(html, pos + 2)
                tag_end = _tag_end(html, name_end)
                if tag_end == -1:
                    break
                pos = tag_end + 1
                continue
            if html.startswith("</>", pos):
                pos += 3
                continue
            end = html.find(">", pos + 2)  # bogus comment
            if end == -1:
                break
            pos = end + 1
            continue
        if not _is_ascii_letter(char):  # "<" is page text
            pos += 1
            continue
        name, name_end = _tag_name(html, pos + 1)
        tag_end = _tag_end(html, name_end)
        if tag_end == -1:  # unterminated tag: rest is inside it
            break
        start = tag_end + 1
        if name == "plaintext":  # rest of the page is text
            break
        if name == "script":
            end, after = _raw_text_end(html, start, name)
            # Everything outside script contents (page text and the
            # tags themselves) is blanked in both views; script
            # spans are offset into page coordinates, in order.
            _add_span(clean_spans, gap_start, start)
            _add_span(masked_spans, gap_start, start)
            script_spans = _js_blank_spans(
                html[start:end], unterminated_comment_raises=False
            )
            for spans, offsets in zip(
                (clean_spans, masked_spans), script_spans, strict=True
            ):
                for index in range(0, len(offsets), 2):
                    _add_span(spans, start + offsets[index], start + offsets[index + 1])
            gap_start = end
            pos = after
            continue
        if name in _RAW_TEXT_ELEMENTS:
            _, pos = _raw_text_end(html, start, name)
            continue
        pos = start
    _add_span(clean_spans, gap_start, size)
    _add_span(masked_spans, gap_start, size)
    clean = _blanked(html, clean_spans)
    del clean_spans
    return clean, _blanked(html, masked_spans)


def parse_page(html: str) -> PageData:
    # Locate declarations on the masked view (string/comment/regex
    # contents blanked); read values from source at the same offsets.
    source, masked = _js_views(extract_bdd_script(html))
    token_match = re.search(
        r"(?:\b(?:var|let|const)\s+|,\s*)epsJeton\s*=\s*([\"'])(.*?)\1",
        masked,
        re.DOTALL,
    )
    players: dict[int, list[str]] = {}
    decoder = json.JSONDecoder()
    # A declarator may also follow a comma: var eps1 = [...], eps2 = [...];
    declaration = re.compile(r"(?:\b(?:var|let|const)\s+|,\s*)eps(\d+)\s*=\s*")
    array_punct = re.compile(r"[,\[\]]")
    pos = 0
    while (match := declaration.search(masked, pos)) is not None:
        digits = match[1].lstrip("0")
        if len(digits) > 9:
            raise LinkError("Invalid episode array")
        episode = int(digits or "0")
        if episode not in players and len(players) >= _MAX_EPISODES:
            raise LinkError(f"Too many episodes in page (limit {_MAX_EPISODES})")
        # Count commas on the masked view before raw_decode builds
        # the list: string/comment contents are blanked there, so
        # commas inside URLs do not count, and a flat array of N
        # refs has N-1 commas. Nested commas count too, which only
        # makes an invalid array fail earlier. The scan stops at
        # the cap, so a trapped array is refused without being
        # built; depth tracking keeps a nested first element from
        # hiding the commas after it.
        start = match.end()
        while start < len(masked) and masked[start] in " \t\r\n":
            start += 1
        if start < len(masked) and masked[start] == "[":
            depth = 0
            commas = 0
            for punct in array_punct.finditer(masked, start):
                char = punct.group()
                if char == ",":
                    commas += 1
                    if commas >= _MAX_REFS_PER_EPISODE:
                        raise LinkError(
                            "Too many player references for episode "
                            f"{episode} (limit {_MAX_REFS_PER_EPISODE})"
                        )
                elif char == "[":
                    depth += 1
                else:
                    depth -= 1
                    if depth == 0:
                        break
        # raw_decode reads the JSON array itself, so ';' or ']' inside
        # a quoted URL no longer ends it early (the old [^;]*? regex
        # rejected such arrays). Only a statement terminator may
        # follow: ';', ',' (next declarator), a newline (ASI), '}' or EOF.
        try:
            values, end = decoder.raw_decode(source, match.end())
        except (ValueError, RecursionError) as exc:
            raise LinkError("Unsupported episode array syntax (expected JSON)") from exc
        rest = source[end:].lstrip(" \t\r")
        if rest and not rest.startswith((";", ",", "\n", "}")):
            raise LinkError("Unsupported episode array syntax (expected JSON)")
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise LinkError("Invalid episode array")
        players[episode] = values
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
    token: str = (
        source[token_match.start(2) : token_match.end(2)]
        if token_match is not None
        else ""
    )
    final = bool(re.search(r"\bepsOrdreFinal\s*=\s*true\b", masked))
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
