"""Shared helpers used across the package (not public API).

Non-underscore names here -- and in sibling modules such as
``site_http`` -- are the package-internal interface: other modules
of ``anime_sama_api`` may import them, but they are not exported
from the package root and carry no stability promise. Underscore
names are private to their own module and must not be imported by
a sibling (see "Package-internal interface" in GLOSSARY.md).
"""

import ipaddress
import os
import re
from collections.abc import Callable
from html import unescape
from pathlib import Path
from typing import Any, get_args
from urllib.parse import SplitResult, unquote, urlsplit


def clean_html(value: str) -> str:
    """Strip tags and entities from an HTML fragment, collapsing space.

    One forward scan replaces the ``<[^>]*>`` regex, quadratic on
    unclosed tags (audit tour 4, point 2): each ``<`` jumps to its
    ``>``, or ends the scan keeping the rest verbatim, exactly as
    the regex left an unclosed tag. Entities decode after tag
    stripping (so ``&lt;b&gt;`` stays text), then space collapses.
    """
    parts: list[str] = []
    pos = 0
    while True:
        start = value.find("<", pos)
        end = value.find(">", start + 1) if start != -1 else -1
        if end == -1:
            parts.append(value[pos:])
            break
        parts.append(value[pos:start])
        parts.append(" ")
        pos = end + 1
    return " ".join(unescape("".join(parts)).split())


def _comment_spans(source: str) -> list[tuple[int, int | None]]:
    """Spans of comments outside quoted strings, in order.

    A span's end is None when the comment is unterminated (scanning
    then stops). A quote right after a letter or digit does not open
    a string in page text: ``l'anime`` must not shelter a
    following real comment, while quoted names
    (``panneauAnime("...")``, ``newSPF('...')``) keep any comment
    markers they contain.
    """
    markers = [("/*", "*/"), ("<!--", "-->")]
    spans: list[tuple[int, int | None]] = []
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
        if char in "\"'`" and not (i and source[i - 1].isalnum()):
            quote = char
            i += 1
            continue
        for opener, closer in markers:
            if source.startswith(opener, i):
                end = source.find(closer, i + len(opener))
                spans.append((i, None if end == -1 else end + len(closer)))
                i = len(source) if end == -1 else end + len(closer)
                break
        else:
            i += 1
    return spans


def remove_some_js_comments(string: str) -> str:
    """Remove ``/* */`` and ``<!-- -->`` comments from a page.

    Quote-aware: comment markers inside a quoted
    season/episode name are kept instead of corrupting the name.
    ``//`` is not a comment here (URLs in page text survive) and an
    unterminated comment is left as-is, as before.
    """
    spans: list[tuple[int, int]] = []
    for start, end in _comment_spans(string):
        if end is not None:
            spans.append((start, end))
    if not spans:
        return string
    parts = []
    pos = 0
    for start, end in spans:
        parts.append(string[pos:start])
        pos = end
    parts.append(string[pos:])
    return "".join(parts)


def bounded_int(digits: str) -> int | None:
    """Parse a site counter of at most 9 digits, or None when longer.

    An unbounded ``[0-9]+`` match fed to ``int()`` raises ``ValueError``
    past Python's 4300-digit conversion limit; an absurd count is
    treated as absent instead.
    """
    return int(digits) if len(digits) <= 9 else None


def is_literal(
    value: Any,
    Lit: Any,
    callback_when_false: Callable[[Any], None] = lambda _: None,
) -> bool:
    if value in get_args(Lit):
        return True
    callback_when_false(value)
    return False


# Compatibility alias: the pre-rename name keeps working.
is_Literal = is_literal

_MAX_PERCENT_DECODE_ROUNDS = 5


def decoded_traversal(segment: str) -> str | None:
    """Return the decoded form of *segment* when it is or hides a traversal.

    Percent-escapes are decoded repeatedly, at most
    ``_MAX_PERCENT_DECODE_ROUNDS`` times: a single decode misses
    ``%2e%2e%2fetc`` (``../etc``, not equal to ``..``) and double
    encoding (``%252e%252e%252fetc``). A segment that still changes
    past the bound fails closed -- its partially decoded form is
    returned. Otherwise the decoded form is returned when it is
    ``.``/``..`` or contains a ``/`` or backslash separator (encoded
    in the raw segment, whose caller split on the raw separators),
    and ``None`` for a legitimate segment: ``100%25`` decodes to
    ``100%`` and ``50%2e5`` to ``50.5``, neither of which is refused.
    """
    decoded = segment
    for _ in range(_MAX_PERCENT_DECODE_ROUNDS):
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    else:
        if unquote(decoded) != decoded:
            return decoded
    if decoded in (".", "..") or "/" in decoded or "\\" in decoded:
        return decoded
    return None


_HOST_LABEL_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


def canonical_host(hostname: str | None) -> str | None:
    """Return the canonical form of *hostname*, or None when invalid.

    The one host spelling every origin/host comparison and the
    public-URL validation share: lowercased, a single trailing DNS
    root dot dropped (``example.test.`` is ``example.test``; two
    dots are an empty label and invalid), Unicode labels
    IDNA-encoded with the stdlib codec (as ``host_key`` already
    did, so ``münchen.de`` is ``xn--mnchen-3ya.de``) and then held
    to LDH labels (no ``_``, no leading/trailing hyphen, no empty
    label, percent-encoding never decoded). An IP-like host (last
    label numeric or ``0x``-hex) is accepted only as a canonical
    dotted-quad IPv4: alternative forms (``127.1``,
    ``2130706433``, ``0x7f000001``, ``0177.0.0.1``) are rejected,
    never rewritten. A bracketed IPv6 host (``hostname`` strips
    the brackets) canonicalises compressed via ``ipaddress``;
    zone IDs are not public hosts and are rejected.
    """
    if not hostname:
        return None
    host = hostname.lower()
    if ":" in host:
        if "%" in host:
            return None
        try:
            return str(ipaddress.IPv6Address(host))
        except ValueError:
            return None
    host = host.removesuffix(".")
    if not host or "%" in host:
        return None
    labels = host.split(".")
    if any(not label for label in labels):
        return None
    last = labels[-1]
    if last.isascii() and (
        last.isdigit()
        or (last.startswith("0x") and all(c in "0123456789abcdef" for c in last[2:]))
    ):
        if len(labels) != 4 or any(
            not label.isascii()
            or not label.isdigit()
            or (len(label) > 1 and label[0] == "0")
            or len(label) > 3
            or int(label) > 255
            for label in labels
        ):
            return None
        return host
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    labels = ascii_host.split(".")
    if len(ascii_host) > 253 or any(
        _HOST_LABEL_RE.fullmatch(label) is None for label in labels
    ):
        return None
    for label in labels:
        if label.startswith("xn--"):
            try:
                round_trip = label.encode("ascii").decode("idna")
                if round_trip.encode("idna").decode("ascii") != label:
                    return None
            except UnicodeError:
                return None
    return ascii_host


def parse_http_url(url: object) -> SplitResult | None:
    """Parse *url* as a public absolute http(s) URL, or return None.

    Shared by every public URL entry point (``AnimeSama`` site URL,
    ``Catalogue``/``Season`` page URLs, player URLs): the URL must be
    a non-empty ``str`` without whitespace, control characters or
    backslashes, with an http(s) scheme and a valid host (see
    ``canonical_host``: no ``...``/``_``/percent-encoded host, no
    alternative IPv4 form), without userinfo
    (``user@host``, even empty), without a bare (unbracketed) IPv6
    host, with a valid port when present, and without ``.``/``..``
    path segments or encoded separators (percent-encoded forms
    included, however many layers deep). Callers turn
    ``None`` into their documented error (``ValueError`` for
    construction, ``LinkError`` for player URLs) and add their own
    constraints (page path, query/fragment).
    """
    if (
        not isinstance(url, str)
        or not url
        or "\\" in url
        or any(char.isspace() or not char.isprintable() for char in url)
    ):
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
        _port = parts.port
    except ValueError:
        return None
    hostport = parts.netloc.rpartition("@")[2]
    if (
        parts.scheme not in ("http", "https")
        or canonical_host(host) is None
        or "@" in parts.netloc
        or (not hostport.startswith("[") and hostport.count(":") > 1)
        or any(
            decoded_traversal(segment) is not None for segment in parts.path.split("/")
        )
    ):
        return None
    return parts


def atomic_write_bytes(path: Path, data: bytes) -> None:
    # Unique tmp sibling + exclusive creation, refusing a planted
    # symlink: writing *path* directly would follow a symlink
    # planted there onto its target, while os.replace replaces
    # the symlink itself.
    while True:
        tmp = path.with_name(f"{path.name}.{os.urandom(8).hex()}.tmp")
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
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
