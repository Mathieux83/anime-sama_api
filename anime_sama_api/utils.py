import functools
import operator
import re
from collections.abc import Callable, Generator, Iterable
from html import unescape
from typing import Any, TypeVar, get_args
from urllib.parse import SplitResult, unquote, urlsplit

T = TypeVar("T")


def split_and_strip(string: str, delimiters: Iterable[str] | str) -> list[str]:
    if isinstance(delimiters, str):
        return [part.strip() for part in string.split(delimiters)]
    string_list = [string]
    for delimiter in delimiters:
        string_list = functools.reduce(
            operator.iadd, (part.split(delimiter) for part in string_list), []
        )
    return [part.strip() for part in string_list]


def clean_html(value: str) -> str:
    """Strip tags and entities from an HTML fragment, collapsing space."""
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]*>", " ", value))).strip()


def remove_some_js_comments(string: str) -> str:
    string = re.sub(r"/\*[\W\w]*?\*/", "", string)
    return re.sub(r"<!--[\W\w]*?-->", "", string)


def is_literal(
    value: Any,
    Lit: Any,
    callback_when_false: Callable[[Any], None] = lambda _: None,
) -> bool:
    if value in get_args(Lit):
        return True
    callback_when_false(value)
    return False


def filter_literal(
    iterable: Iterable[Any],
    Lit: T,
    callback_when_false: Callable[[Any], None] = lambda _: None,
) -> Generator[T, None, None]:
    return (value for value in iterable if is_literal(value, Lit, callback_when_false))


# Compatibility alias: the pre-rename name keeps working.
is_Literal = is_literal


def parse_http_url(url: object) -> SplitResult | None:
    """Parse *url* as a public absolute http(s) URL, or return None.

    Shared by every public URL entry point (``AnimeSama`` site URL,
    ``Catalogue``/``Season`` page URLs, player URLs): the URL must be
    a non-empty ``str`` without whitespace, control characters or
    backslashes, with an http(s) scheme and a host, without userinfo
    (``user@host``, even empty), without a bare (unbracketed) IPv6
    host, with a valid port when present, and without ``.``/``..``
    path segments (percent-encoded forms included). Callers turn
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
        or not host
        or "@" in parts.netloc
        or (not hostport.startswith("[") and hostport.count(":") > 1)
        or any(unquote(segment) in (".", "..") for segment in parts.path.split("/"))
    ):
        return None
    return parts
