import functools
import operator
import re
from collections.abc import Callable, Generator, Iterable
from html import unescape
from itertools import zip_longest
from typing import Any, TypeVar, cast, get_args

T = TypeVar("T")
NO_VALUE = object()


def zip_varlen(*iterables: Iterable[T]) -> list[list[T]]:
    return cast(
        list[list[T]],
        [
            [entry for entry in row if entry is not NO_VALUE]
            for row in zip_longest(*iterables, fillvalue=NO_VALUE)
        ],
    )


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
