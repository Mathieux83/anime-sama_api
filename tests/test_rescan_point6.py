"""Rescan point 6: vidmoly rewriting must touch the exact hostname only.

``Players`` used a plain string replace of ``vidmoly.to`` by
``vidmoly.net`` on the whole URL: a ``vidmoly.to`` in the path,
query, fragment or userinfo, or as part of a longer hostname
(``vidmoly.to.evil.test``, ``sub.vidmoly.to``), was rewritten
too, corrupting the URL. Only an exact ``vidmoly.to`` hostname
becomes ``vidmoly.net`` now; the rest of the URL is preserved
byte for byte.
"""

import pytest

from anime_sama_api.episode import Players


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://vidmoly.to/embed/abc", "https://vidmoly.net/embed/abc"),
        (
            "https://vidmoly.to/embed/vidmoly.to?next=vidmoly.to#vidmoly.to",
            "https://vidmoly.net/embed/vidmoly.to?next=vidmoly.to#vidmoly.to",
        ),
        ("https://vidmoly.to:8443/embed/abc", "https://vidmoly.net:8443/embed/abc"),
        (
            "https://vidmoly.to@vidmoly.to/embed/abc",
            "https://vidmoly.to@vidmoly.net/embed/abc",
        ),
        ("https://VIDMOLY.TO/embed/abc", "https://vidmoly.net/embed/abc"),
        ("//vidmoly.to/embed/abc", "//vidmoly.net/embed/abc"),
    ],
)
def test_exact_vidmoly_to_hostname_rewritten(url, expected):
    assert list(Players([url])) == [expected]


@pytest.mark.parametrize(
    "url",
    [
        "https://vidmoly.to.evil.test/embed/abc",
        "https://sub.vidmoly.to/embed/abc",
        "https://notvidmoly.to/embed/abc",
        "https://evil.test/vidmoly.to/embed/abc",
        "https://evil.test/?next=https://vidmoly.to/embed/abc",
        "https://evil.test/#vidmoly.to",
        "https://vidmoly.to@evil.test/embed/abc",
        "https://vidmoly.net/embed/abc",
        "https://[vidmoly.to/embed/abc",
        "vidmoly.to/embed/abc",
    ],
)
def test_vidmoly_to_outside_exact_hostname_untouched(url):
    assert list(Players([url])) == [url]


def test_every_player_rewritten_and_swap_preserved():
    players = Players(
        [
            "https://vidmoly.to/1",
            "https://a.test/vidmoly.to",
            "https://vidmoly.to/3",
        ]
    )
    # Construction swaps the first two, then rewrites exact hostnames.
    assert list(players) == [
        "https://a.test/vidmoly.to",
        "https://vidmoly.net/1",
        "https://vidmoly.net/3",
    ]
