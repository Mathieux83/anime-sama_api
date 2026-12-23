"""Inline episode references and Anime-Sama link API. No JavaScript execution."""

# array[int] annotations: array is only subscriptable at runtime
# from Python 3.12; postponed evaluation keeps 3.11 working.
from __future__ import annotations

import asyncio
import json
import re
from array import array
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import partial
from html.parser import HTMLParser
from typing import Any, cast, get_args
from urllib.parse import urljoin

import httpx

from .langs import LangId
from .site_http import (
    SiteRequestError,
    error_for_response,
    get_with_retries,
    get_without_downgrade,
    host_key,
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
# Player/episode caps: a trapped page inside the body cap could
# otherwise declare millions of refs, extrapolating to hundreds
# of MB of rows and a quadratic season merge. On a real page epsN
# is a player (3-4 of them) and its array holds one reference per
# episode, so the array length is the season's episode count
# (366 for Bleach saison 1, measured 23 Dec 2026). Both bounds sit
# far above the real structure.
_MAX_PLAYERS = 64
_MAX_EPISODES_PER_PLAYER = 10_000
# Declared-language cap, same rationale: a real ``languesDispo``
# lists the season's languages (2 on the measured DBZ page, 9
# known ids today), so the bound sits far above the real structure
# without assuming a maximum number of languages. A longer list is
# unreadable metadata, never a reason to build it.
_MAX_DECLARED_LANGUAGES = 64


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
    # Known language ids the page declares in ``languesDispo``, in
    # declaration order; None when the declaration is absent or
    # unreadable, so the caller falls back to probing every id.
    languages: tuple[LangId, ...] | None = None
    # Per-link host/state declared by ``epsMeta`` (link id ->
    # (host, state)), internal ranking metadata only: state 1/2
    # marks a deleted video. Empty when absent or unreadable, so
    # resolution falls back to resolving every reference.
    link_meta: dict[str, tuple[str, int | None]] = field(
        default_factory=dict, repr=False, compare=False
    )
    # Host aliases declared by ``lecteursInfos`` (host -> (name,
    # dead)), internal only: several hosts share one player name
    # (ansembed.net is Vidmoly, ~8 domains are VOE) and a dead
    # host is dropped before resolution. Empty when absent or
    # unreadable.
    host_infos: dict[str, tuple[str | None, bool]] = field(
        default_factory=dict, repr=False, compare=False
    )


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


# Linear HTML-context script extraction (tour 5 vague 2 point 3,
# revue 5 point 4): searching ``<script\b`` anywhere read fake
# calls inside ``<script-foo>``, ``<textarea>``/``<style>``/
# ``<title>`` raw text or another tag's quoted attribute as
# JavaScript, and a fake unterminated ``/*`` could swallow the
# real script after it, since ``</script-foo>`` never ended the
# fake span; symmetrically ``</script foo>`` did not close a real
# script, so following page text was read as JavaScript. The
# scanner below walks HTML context instead: a tag name is exact
# (only HTML whitespace, ``/`` or ``>`` ends it, so
# ``script-foo``/``script.foo`` are custom elements whose children
# are still scanned), every tag end is quote-aware (attribute
# text is never markup), raw-text/RCDATA elements are skipped to
# their conforming end tag, and a script end tag may carry
# attributes or a trailing solidus, as in HTML tokenization.
# Revue 5 point 4 adds the context the first walk lacked:
# ``<template>`` content is inert (nested templates included),
# ``<noscript>`` is raw text while scripting is enabled, foreign
# content (``<svg>``/``<math>``) honours the self-closing flag --
# a self-closing foreign script is empty and must not swallow the
# real script after it, while a non-self-closing SVG script
# executes and still counts (a MathML script does not) -- with
# HTML/MathML integration points, breakout tags and CDATA
# sections, and script data is scanned through the escaped /
# double-escaped states, so ``<!--<script></script>`` inside a
# script only unwinds one level instead of closing it. Only
# context-bearing elements (template, svg/math, integration
# points) are stacked, each entry is popped at most once, and
# every search advances past what it scanned -- tag names are
# only compared up to the longest special name -- so a trapped
# page stays linear and bounded.
_TAG_NAME_RE = re.compile(r"[^ \t\n\f\r/>]+")
_TAG_SPACE_RE = re.compile(r"[ \t\n\f\r]*")
_ATTR_NAME_RE = re.compile(r"[^\s/>=]+")
_UNQUOTED_VALUE_RE = re.compile(r"[^\s>]+")
# Raw-text / RCDATA in HTML context; noscript is raw text while
# scripting is enabled. In foreign content these names are
# ordinary elements (title/desc are SVG integration points).
_RAW_TEXT_ELEMENTS = frozenset(
    ["iframe", "noembed", "noframes", "noscript", "style", "textarea", "title", "xmp"]
)
_END_TAG_RES = {
    name: re.compile(rf"</{name}(?=[ \t\n\f\r/>])", re.IGNORECASE)
    for name in _RAW_TEXT_ELEMENTS | {"script"}
}
# Longest name worth distinguishing ("annotation-xml"); longer
# names are ordinary elements and are never copied or lowercased
# whole.
_MAX_SPECIAL_TAG_NAME = len("annotation-xml")
_COMMENT_END_RE = re.compile(r"--!?>")
# Script-data tokens: comment open/close drive the escaped and
# double-escaped states, a nested <script> enters the latter and
# its </script> only leaves it again.
_SCRIPT_TOKEN_RE = re.compile(
    r"<!--|-->|</script(?=[ \t\n\f\r/>])|<script(?=[ \t\n\f\r/>])",
    re.IGNORECASE,
)
_SVG_INTEGRATION_POINTS = frozenset({"desc", "foreignobject", "title"})
_MATH_INTEGRATION_POINTS = frozenset({"mi", "mn", "mo", "ms", "mtext"})
# Start/end tags that break out of foreign content back to HTML
# (font only with a color, face or size attribute).
_FONT_BREAKOUT_ATTRS = frozenset({"color", "face", "size"})
_ENCODING_ATTR = frozenset({"encoding"})
_BREAKOUT_ELEMENTS = frozenset(
    [
        "b",
        "big",
        "blockquote",
        "body",
        "br",
        "center",
        "code",
        "dd",
        "div",
        "dl",
        "dt",
        "em",
        "embed",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "head",
        "hr",
        "i",
        "li",
        "listing",
        "menu",
        "meta",
        "nobr",
        "ol",
        "p",
        "pre",
        "ruby",
        "s",
        "small",
        "span",
        "strong",
        "strike",
        "sub",
        "sup",
        "table",
        "tt",
        "u",
        "ul",
        "var",
    ]
)


def _skip_tag_space(html: str, pos: int) -> int:
    match = _TAG_SPACE_RE.match(html, pos)
    return match.end() if match is not None else pos


def _tag_end(html: str, pos: int) -> tuple[int, bool]:
    """(index of the ``>`` ending a tag or -1, self-closing flag).

    *pos* is just past the tag name. Attributes are walked one by
    one so only a quote starting an attribute value (right after
    ``=``, spaces allowed) opens a quoted span: a ``>`` inside it
    -- or a whole fake ``panneauAnime``/``resetListe`` call --
    stays attribute text, while an apostrophe in an unquoted value
    (``data-x=don't``) opens nothing. The self-closing flag is set
    only by a ``/`` immediately before the ``>`` in
    before-attribute position: ``foo=bar/>`` (the solidus is part
    of the unquoted value) and ``/ >`` do not set it. Every step
    consumes input, so the scan stays linear; EOF or an
    unterminated quoted value means the tag never ends.
    """
    size = len(html)
    while pos < size:
        pos = _skip_tag_space(html, pos)
        if pos >= size:
            break
        char = html[pos]
        if char == ">":
            return pos, False
        if char == "/":
            if pos + 1 < size and html[pos + 1] == ">":
                return pos + 1, True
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
                return -1, False
            pos = end + 1
        elif char != ">":
            value = _UNQUOTED_VALUE_RE.match(html, pos)
            pos = value.end() if value is not None else pos + 1
        # char == ">": the loop top returns it.
    return -1, False


def _find_attr(
    html: str, pos: int, tag_end: int, targets: frozenset[str]
) -> tuple[str, str] | None:
    """First attribute in *targets* as (name, value), or None.

    Walks the attributes between the tag name and *tag_end* the
    same quote-aware way as ``_tag_end``, so a lookalike inside a
    quoted value (``data-x=" color=red"``) is not an attribute.
    Names longer than every target are never copied; the first
    occurrence wins, as in HTML. A valueless attribute has value
    ``""``.
    """
    longest = max(len(target) for target in targets)
    while pos < tag_end:
        pos = _skip_tag_space(html, pos)
        if pos >= tag_end:
            break
        if html[pos] == "/":
            pos += 1
            continue
        name_match = _ATTR_NAME_RE.match(html, pos)
        if name_match is None:  # a stray "="
            pos += 1
            continue
        name = (
            html[pos : name_match.end()].lower()
            if name_match.end() - pos <= longest
            else ""
        )
        pos = _skip_tag_space(html, name_match.end())
        value = ""
        if pos < tag_end and html[pos] == "=":
            pos = _skip_tag_space(html, pos + 1)
            if pos < tag_end and html[pos] in "\"'":
                end = html.find(html[pos], pos + 1)
                value = html[pos + 1 : end]
                pos = end + 1
            elif pos < tag_end:
                value_match = _UNQUOTED_VALUE_RE.match(html, pos)
                if value_match is not None:
                    value = html[pos : value_match.end()]
                    pos = value_match.end()
        if name in targets:
            return name, value
    return None


def _tag_name(html: str, pos: int) -> tuple[str, int]:
    """(lowercased name, index just past it) for a tag at *pos*.

    The caller checked an ASCII letter at *pos*, so the name
    pattern always matches. Names longer than any special element
    return ``""`` (ordinary element) without being copied: a
    trapped page can carry a megabyte-long tag name.
    """
    match = cast("re.Match[str]", _TAG_NAME_RE.match(html, pos))
    if match.end() - pos > _MAX_SPECIAL_TAG_NAME:
        return "", match.end()
    return html[pos : match.end()].lower(), match.end()


def _raw_text_end(html: str, pos: int, name: str) -> tuple[int, int]:
    """(content end, index past the end tag) of a raw-text element.

    Only a conforming end tag closes it: the exact name followed
    by HTML whitespace, ``/`` or ``>``, then a quote-aware tag
    end, so attributes (``</style foo="a>b">``) and a trailing
    solidus close it while ``</style-foo>`` is content. No
    conforming end tag -- or one that never ends -- reads to end
    of file. The candidate search and the single tag walk are
    disjoint from the caller's advance, so the scan stays linear
    even on repeated lookalike end tags.
    """
    candidate = _END_TAG_RES[name].search(html, pos)
    if candidate is None:
        return len(html), len(html)
    tag_end, _ = _tag_end(html, candidate.end())
    if tag_end == -1:
        return len(html), len(html)
    return candidate.start(), tag_end + 1


def _comment_end(html: str, pos: int) -> int:
    """Index just past the comment opening at *pos*, or -1.

    ``<!-->`` and ``<!--->`` are abruptly closed comments; any
    other comment ends at the first ``-->`` or ``--!>``.
    """
    if html.startswith(("<!-->", "<!--->"), pos):
        return pos + 5 + (html[pos + 4] == "-")
    end = _COMMENT_END_RE.search(html, pos + 4)
    return end.end() if end is not None else -1


def _script_end(html: str, pos: int) -> tuple[int, int]:
    """(content end, index past the end tag) of an HTML script.

    Script data has escaped states: ``<!--`` enters the escaped
    state, a nested ``<script`` there enters the double-escaped
    state, and the matching ``</script>`` only unwinds back to
    escaped -- it does not close the element. ``-->`` leaves
    either escaped state for plain script data (including the
    abrupt ``<!-->``/``<!--->``, which never stay escaped), and
    a ``</script>`` in script data or the escaped state closes
    the element, with the usual quote-aware tag end. Lookalike
    names (``<script-foo>``, ``<scriptx>``) enter nothing. Every
    token search resumes past the token it consumed (past the
    ``<!--`` opener's dashes, so an overlapping ``-->`` is still
    seen), so the scan stays linear.
    """
    state = 0  # 0 script data, 1 escaped, 2 double-escaped
    while (token := _SCRIPT_TOKEN_RE.search(html, pos)) is not None:
        text = token.group().lower()
        if text == "<!--":
            if state == 0:
                state = 1
            pos = token.start() + 2
        elif text == "-->":
            state = 0
            pos = token.end()
        elif text == "<script":
            if state == 1:
                state = 2
            pos = token.end()
        elif state == 2:  # </script> only unwinds one level
            state = 1
            pos = token.end()
        else:
            tag_end, _ = _tag_end(html, token.end())
            if tag_end == -1:
                return len(html), len(html)
            return token.start(), tag_end + 1
    return len(html), len(html)


def _foreign_script_end(html: str, pos: int) -> tuple[int, int, array[int]]:
    """(content end, index past the end tag, markup spans).

    Foreign script content is ordinary data, not script data:
    comments and CDATA sections are markup, so a ``</script>``
    inside either does not close the element, and a nested
    non-self-closing ``<script>`` needs its own end tag. The
    markup spans (comments, CDATA markers, nested tags, in page
    coordinates) are not script text and are blanked from the
    JS views; the text between them is, at its own offsets. No
    end tag reads to end of file.
    """
    size = len(html)
    depth = 0
    markup: array[int] = array("I")
    while pos < size:
        lt = html.find("<", pos)
        if lt == -1:
            break
        if html.startswith("<!--", lt):
            end = _comment_end(html, lt)
            if end == -1:
                break
            _add_span(markup, lt, end)
            pos = end
            continue
        if html.startswith("<![CDATA[", lt):
            end = html.find("]]>", lt + 9)
            if end == -1:
                break
            _add_span(markup, lt, lt + 9)
            _add_span(markup, end, end + 3)
            pos = end + 3
            continue
        if lt + 1 < size and _is_ascii_letter(html[lt + 1]):
            name, name_end = _tag_name(html, lt + 1)
            tag_end, self_closing = _tag_end(html, name_end)
            if tag_end == -1:
                break
            if name == "script":
                if not self_closing:
                    depth += 1
            elif depth == 0 and (
                name in _BREAKOUT_ELEMENTS
                or (
                    name == "font"
                    and _find_attr(html, name_end, tag_end, _FONT_BREAKOUT_ATTRS)
                    is not None
                )
            ):
                # A breakout tag pops the foreign script element;
                # the caller reprocesses it in HTML context.
                return lt, lt, markup
            _add_span(markup, lt, tag_end + 1)
            pos = tag_end + 1
            continue
        if lt + 2 < size and html[lt + 1] == "/" and _is_ascii_letter(html[lt + 2]):
            name, name_end = _tag_name(html, lt + 2)
            tag_end, _ = _tag_end(html, name_end)
            if tag_end == -1:
                break
            if name == "script":
                if depth == 0:
                    return lt, tag_end + 1, markup
                depth -= 1
            elif depth == 0 and (name in _BREAKOUT_ELEMENTS or name == "font"):
                return lt, lt, markup
            _add_span(markup, lt, tag_end + 1)
            pos = tag_end + 1
            continue
        pos = lt + 1
    return size, size, markup


def _is_ascii_letter(char: str) -> bool:
    return "a" <= char <= "z" or "A" <= char <= "Z"


def _stack_context(stack: list[tuple[str, str]]) -> str:
    """Parsing context of the stacked elements' children.

    ``"html"``, ``"svg"`` or ``"math"``: foreign elements keep
    their namespace, integration points (SVG
    foreignObject/desc/title, MathML text elements, and
    annotation-xml with an HTML encoding, stacked as ``html``)
    switch their children back to HTML.
    """
    if not stack:
        return "html"
    name, namespace = stack[-1]
    if namespace == "html":
        return "html"
    if namespace == "svg" and name in _SVG_INTEGRATION_POINTS:
        return "html"
    if namespace == "math" and name in _MATH_INTEGRATION_POINTS:
        return "html"
    return namespace


def page_js_views(html: str) -> tuple[str, str]:
    """(comment-free, masked) JS views of a whole page, same length.

    Only executable ``<script>`` contents are JavaScript: HTML
    scripts and non-self-closing SVG scripts outside any
    ``<template>``. They go through ``_js_views`` (an
    unterminated block comment blanks that script's rest),
    everything else is blanked, newlines kept. Page text
    (``l'anime``, bare URLs) cannot open a string or comment
    hiding a call, and a fake call in a ``//`` comment or a
    string is invisible on the masked view; real arguments are
    read from the comment-free view at the same offsets. Fake
    calls inside raw-text elements, other tags' attributes,
    custom elements, HTML comments, inert template/noscript
    content or MathML scripts never reach the JS views, and a
    self-closing foreign script swallows nothing after it.
    """
    clean_spans: array[int] = array("I")
    masked_spans: array[int] = array("I")
    size = len(html)
    pos = 0
    gap_start = 0
    # Context-bearing open elements: (name, namespace). Ordinary
    # elements are not stacked; their end tags change nothing.
    stack: list[tuple[str, str]] = []
    stacked: dict[str, int] = {}
    template_depth = 0

    def push(name: str, namespace: str) -> None:
        nonlocal template_depth
        stack.append((name, namespace))
        stacked[name] = stacked.get(name, 0) + 1
        if name == "template":
            template_depth += 1

    def pop() -> tuple[str, str]:
        nonlocal template_depth
        entry = stack.pop()
        stacked[entry[0]] -= 1
        if entry[0] == "template":
            template_depth -= 1
        return entry

    def pop_to(name: str) -> None:
        while stack and pop()[0] != name:
            pass

    def pop_foreign() -> None:
        # Breakout: pop until children parse as HTML again (an
        # integration point, a template, or plain HTML).
        while stack and _stack_context(stack) != "html":
            pop()

    def add_script(start: int, end: int, markup: array[int] | None = None) -> None:
        nonlocal gap_start
        # Everything outside script contents (page text and the
        # tags themselves) is blanked in both views; script spans
        # are offset into page coordinates, in order. Foreign
        # markup inside the content is blanked first, so the JS
        # scan sees the script text a browser would execute.
        _add_span(clean_spans, gap_start, start)
        _add_span(masked_spans, gap_start, start)
        source = html[start:end]
        if markup:
            relative = array("I", (offset - start for offset in markup))
            source = _blanked(source, relative)
        script_spans = _js_blank_spans(source, unterminated_comment_raises=False)
        for spans, offsets in zip(
            (clean_spans, masked_spans), script_spans, strict=True
        ):
            # Merge the markup spans with the JS spans, both in
            # increasing offset order.
            markup_index = 0
            markup_count = len(markup) if markup else 0
            for index in range(0, len(offsets), 2):
                span_start = start + offsets[index]
                while (
                    markup is not None
                    and markup_index < markup_count
                    and markup[markup_index] < span_start
                ):
                    _add_span(
                        spans,
                        markup[markup_index],
                        markup[markup_index + 1],
                    )
                    markup_index += 2
                _add_span(spans, span_start, start + offsets[index + 1])
            while markup is not None and markup_index < markup_count:
                _add_span(spans, markup[markup_index], markup[markup_index + 1])
                markup_index += 2
        gap_start = end

    while pos < size:
        lt = html.find("<", pos)
        if lt == -1:
            break
        pos = lt
        if html.startswith("<!--", pos):
            end = _comment_end(html, pos)
            if end == -1:  # unterminated: rest is comment
                break
            pos = end
            continue
        if pos + 1 >= size:
            break
        char = html[pos + 1]
        if char in "!?":
            if (
                char == "!"
                and _stack_context(stack) != "html"
                and (html.startswith("<![CDATA[", pos))
            ):
                end = html.find("]]>", pos + 9)
                if end == -1:  # unterminated CDATA: rest is text
                    break
                pos = end + 3
                continue
            # Doctype / bogus comment, to the first ">".
            end = html.find(">", pos + 2)
            if end == -1:
                break
            pos = end + 1
            continue
        if char == "/":
            if pos + 2 < size and _is_ascii_letter(html[pos + 2]):
                name, name_end = _tag_name(html, pos + 2)
                tag_end, _ = _tag_end(html, name_end)
                if tag_end == -1:
                    break
                pos = tag_end + 1
                if _stack_context(stack) != "html" and (
                    name in _BREAKOUT_ELEMENTS or name == "font"
                ):
                    pop_foreign()
                elif stacked.get(name, 0):
                    pop_to(name)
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
        tag_end, self_closing = _tag_end(html, name_end)
        if tag_end == -1:  # unterminated tag: rest is inside it
            break
        start = tag_end + 1
        context = _stack_context(stack)
        if context != "html" and (
            name in _BREAKOUT_ELEMENTS
            or (
                name == "font"
                and _find_attr(html, name_end, tag_end, _FONT_BREAKOUT_ATTRS)
                is not None
            )
        ):
            pop_foreign()
            context = "html"
        if context == "html":
            if name == "plaintext":  # rest of the page is text
                break
            if name == "template":
                # Inert content; the self-closing flag is ignored
                # on HTML elements, template included.
                push(name, "html")
            elif name in ("math", "svg"):
                # A self-closing foreign root is an empty element
                # and opens no foreign content.
                if not self_closing:
                    push(name, name)
            elif name == "script":
                end, pos = _script_end(html, start)
                if not template_depth:
                    add_script(start, end)
                continue
            elif name in _RAW_TEXT_ELEMENTS:
                _, pos = _raw_text_end(html, start, name)
                continue
            pos = start
            continue
        # Foreign content: the self-closing flag is honoured, and
        # raw-text/template/noscript names are ordinary elements.
        if name in ("math", "svg"):
            if not self_closing:
                push(name, name)
        elif context == "svg" and name in _SVG_INTEGRATION_POINTS:
            if not self_closing:
                push(name, "svg")
        elif context == "math" and (
            name in _MATH_INTEGRATION_POINTS or name == "annotation-xml"
        ):
            if not self_closing:
                namespace = "math"
                if name == "annotation-xml":
                    encoding = _find_attr(html, name_end, tag_end, _ENCODING_ATTR)
                    if encoding is not None and encoding[1].lower() in (
                        "application/xhtml+xml",
                        "text/html",
                    ):
                        namespace = "html"
                push(name, namespace)
        elif name == "script" and not self_closing:
            end, pos, markup = _foreign_script_end(html, start)
            if context == "svg" and not template_depth:
                add_script(start, end, markup)
            continue
        pos = start
    _add_span(clean_spans, gap_start, size)
    _add_span(masked_spans, gap_start, size)
    clean = _blanked(html, clean_spans)
    del clean_spans[:]
    return clean, _blanked(html, masked_spans)


def _declared_languages(source: str, masked: str) -> tuple[LangId, ...] | None:
    """Known language ids declared by ``languesDispo``, or None.

    The declaration is located on the masked view (a decoy inside a
    string or comment is blanked there) and read from *source* at
    the same offsets, with the same bounds as the eps arrays: a
    JSON array literal only, commas counted on the masked view
    before decoding so a giant list is refused without being built,
    and only a statement terminator may follow it. Entries are
    filtered to the known language ids and deduplicated; unknown
    ids and wrong types are ignored. Absent, unreadable, oversized
    or empty of known ids returns None -- the declaration is
    optional metadata, so it never raises, unlike the eps arrays.
    """
    match = re.search(
        r"(?:\b(?:var|let|const)\s+|,\s*)languesDispo\s*=\s*",
        masked,
    )
    if match is None:
        return None
    start = match.end()
    while start < len(masked) and masked[start] in " \t\r\n":
        start += 1
    if start >= len(masked) or masked[start] != "[":
        return None
    depth = 0
    commas = 0
    closed = False
    for punct in re.compile(r"[,\[\]]").finditer(masked, start):
        char = punct.group()
        if char == ",":
            commas += 1
            if commas >= _MAX_DECLARED_LANGUAGES:
                return None
        elif char == "[":
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                closed = True
                break
    if not closed:
        return None
    try:
        values, end = json.JSONDecoder().raw_decode(source, match.end())
    except (ValueError, RecursionError):
        return None
    rest = source[end:].lstrip(" \t\r")
    if rest and not rest.startswith((";", ",", "\n", "}")):
        return None
    if not isinstance(values, list):
        return None
    known = get_args(LangId)
    declared: list[LangId] = []
    for value in values:
        if isinstance(value, str) and value in known and value not in declared:
            declared.append(cast(LangId, value))
    return tuple(declared) or None


def _declared_object(
    source: str, masked: str, name: str, max_commas: int
) -> dict[str, object] | None:
    """JSON object declared as ``name = {...}``, or None.

    Same bounds as ``_declared_languages``: located on the masked
    view (decoys in strings/comments are blanked there), commas
    counted on the masked view before decoding so an oversized
    object is refused without being built, and only a statement
    terminator may follow it. Optional metadata never raises.
    """
    match = re.search(
        rf"(?:\b(?:var|let|const)\s+|,\s*){name}\s*=\s*",
        masked,
    )
    if match is None:
        return None
    start = match.end()
    while start < len(masked) and masked[start] in " \t\r\n":
        start += 1
    if start >= len(masked) or masked[start] != "{":
        return None
    depth = 0
    commas = 0
    closed = False
    for punct in re.compile(r"[,\[\]{}]").finditer(masked, start):
        char = punct.group()
        if char == ",":
            commas += 1
            if commas > max_commas:
                return None
        elif char in "[{":
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                closed = True
                break
    if not closed:
        return None
    try:
        values, end = json.JSONDecoder().raw_decode(source, match.end())
    except (ValueError, RecursionError):
        return None
    rest = source[end:].lstrip(" \t\r")
    if rest and not rest.startswith((";", ",", "\n", "}")):
        return None
    return values if isinstance(values, dict) else None


def _valid_declared_host(value: object) -> str | None:
    """Canonical host key for a declared bare hostname, or None."""
    if not isinstance(value, str) or not value or len(value) > 253:
        return None
    if any(char in value for char in "/@:?#[]\\ \t\r\n"):
        return None
    return host_key(f"//{value}")


def _eps_meta(
    source: str, masked: str, players: dict[int, list[str]]
) -> dict[str, tuple[str, int | None]]:
    """Validated ``epsMeta`` entries for the page's own link ids.

    Only ids the eps arrays actually reference are kept, so the
    result is bounded by the already-capped reference count; the
    comma cap (two per referenced id: one inside ``[host, state]``,
    one between entries, plus slack) refuses a hostile object
    before it is decoded. Entries with an invalid host, a state
    outside {1, 2} or any other shape are ignored, never fatal:
    a lying or unreadable declaration only loses the optimisation.
    """
    needed = {
        ref[5:] for refs in players.values() for ref in refs if ref.startswith("lien:")
    }
    if not needed:
        return {}
    declared = _declared_object(source, masked, "epsMeta", 2 * len(needed) + 64)
    if declared is None:
        return {}
    meta: dict[str, tuple[str, int | None]] = {}
    for link_id, entry in declared.items():
        if link_id not in needed or not isinstance(entry, list):
            continue
        if len(entry) not in (1, 2):
            continue
        host = _valid_declared_host(entry[0])
        if host is None:
            continue
        state = entry[1] if len(entry) == 2 else None
        if state is not None and (
            isinstance(state, bool) or not isinstance(state, int) or state not in (1, 2)
        ):
            continue
        meta[link_id] = (host, state)
    return meta


# lecteursInfos cap: 42 hosts on the measured DBZ page, alias
# domains included, so 512 sits far above the real structure.
_MAX_HOST_INFOS = 512
_MAX_HOST_NAME_CHARS = 64


def _host_infos(source: str, masked: str) -> dict[str, tuple[str | None, bool]]:
    """Validated ``lecteursInfos`` entries: host -> (name, dead).

    Same bounds as ``_eps_meta``: the comma cap (six per entry at
    most: nom/pub/hd/mort plus separators) refuses a hostile
    object before decoding, and more than the entry cap is
    unreadable metadata. Invalid hosts and non-object entries are
    ignored; a name is kept only as bounded text, ``mort`` only
    as the JSON boolean true. ``pub``/``hd`` are not read.
    """
    declared = _declared_object(source, masked, "lecteursInfos", 6 * _MAX_HOST_INFOS)
    if declared is None or len(declared) > _MAX_HOST_INFOS:
        return {}
    infos: dict[str, tuple[str | None, bool]] = {}
    for raw_host, entry in declared.items():
        host = _valid_declared_host(raw_host)
        if host is None or not isinstance(entry, dict):
            continue
        name = entry.get("nom")
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > _MAX_HOST_NAME_CHARS
        ):
            name = None
        infos[host] = (name.strip() if name else None, entry.get("mort") is True)
    return infos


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
        player = int(digits or "0")
        if player not in players and len(players) >= _MAX_PLAYERS:
            raise LinkError(f"Too many players in page (limit {_MAX_PLAYERS})")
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
                    if commas >= _MAX_EPISODES_PER_PLAYER:
                        raise LinkError(
                            "Too many episodes for player "
                            f"{player} (limit {_MAX_EPISODES_PER_PLAYER})"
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
        players[player] = values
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
    # ``languesDispo`` / ``lecteursInfos`` do not live in the bdd
    # script: on real pages (DBZ/Bleach saison 1, measured 23 Dec
    # 2026) a plain inline script after it declares both, while
    # ``epsMeta`` stays in the bdd script. Read those two from the
    # whole-page JS views, whose search perimeter is only
    # executable inline <script> contents -- page text, attributes,
    # HTML comments and raw-text/template/noscript content are
    # blanked, string/comment/regex contents masked -- with the
    # same bounded JSON-literal parsing as before. A duplicate
    # declaration (in the bdd script and elsewhere, or in two
    # inline scripts) resolves first-in-document-order, as the
    # search already did inside the bdd script; later duplicates
    # are ignored.
    page_source, page_masked = page_js_views(html)
    return PageData(
        token,
        players,
        final,
        _declared_languages(page_source, page_masked),
        _eps_meta(source, masked, players),
        _host_infos(page_source, page_masked),
    )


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
