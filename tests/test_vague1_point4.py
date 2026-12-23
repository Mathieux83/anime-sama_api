"""Vague 1 point 4: giant integers in HTML must not crash int().

Python caps int() string conversion (4300 digits by default): a hostile
or broken ``page=<5000 digits>`` pagination link or ``eps<5000 digits>``
array raised an uncaught ValueError. Oversized values are now bounded
before int(): pagination links are ignored with a warning, episode
arrays raise LinkError. Leading zeros do not count toward the bound.
"""

import logging

import pytest

from anime_sama_api.link_resolver import LinkError, parse_page
from anime_sama_api.top_level import AnimeSama

GIANT = "9" * 5000


def _pagination_html(*pages: str) -> str:
    links = "".join(
        f'<a href="/catalogue/?search=test&amp;page={page}">{page}</a>'
        for page in pages
    )
    return f'<div id="list_pagination">{links}</div>'


def test_giant_pagination_page_ignored_with_warning(caplog):
    html = _pagination_html("2", GIANT)
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
        assert AnimeSama._last_search_page(html) == 2
    assert "ignoring" in caplog.text


def test_pagination_page_with_giant_leading_zeros():
    assert AnimeSama._last_search_page(_pagination_html("0" * 5000 + "3")) == 3


def test_giant_eps_index_raises_link_error():
    html = (
        '<script data-source="bdd">'
        f'var eps{GIANT} = ["https://example.test/v"];'
        "</script>"
    )
    with pytest.raises(LinkError):
        parse_page(html)


def test_eps_index_with_giant_leading_zeros():
    html = (
        '<script data-source="bdd">'
        f'var eps{"0" * 5000}1 = ["https://example.test/v"];'
        "</script>"
    )
    assert parse_page(html).players == {1: ["https://example.test/v"]}
