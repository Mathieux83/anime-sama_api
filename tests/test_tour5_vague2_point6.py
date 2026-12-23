"""Tour 5 vague 2 point 6: deferred vidmoly.to must become vidmoly.net.

Direct ``Players`` construction rewrites an exact ``vidmoly.to``
hostname to ``vidmoly.net``, but a deferred ``lien:`` reference that
resolved to ``vidmoly.to`` bypassed the rewrite on both consumption
paths (synchronous ``consume_player``/``sort_and_filter`` and
asynchronous ``aconsume_player``, streaming or with
``prefer_players``). The normalization belongs at the resolution
boundary, exact hostname only: subdomains, longer hostnames and
``vidmoly.to`` in a path/query stay untouched, while case and a
trailing DNS root dot still count as the exact host. ``ban_players``
and ``prefer_players`` must stay coherent with the rewrite: naming
either ``vidmoly.to`` or ``vidmoly.net`` (any case, optional root
dot) bans/prefers the normalized player, and only that exact host.
"""

import pytest

from anime_sama_api.episode import Players
from tests.helpers import make_episode

EXACT = "https://vidmoly.to/embed/abc?next=vidmoly.to#vidmoly.to"
NORMALIZED = "https://vidmoly.net/embed/abc?next=vidmoly.to#vidmoly.to"
NON_EXACT = [
    "https://sub.vidmoly.to/embed/abc",
    "https://vidmoly.to.evil.test/embed/abc",
    "https://evil.test/vidmoly.to/embed/abc",
]


def test_sync_deferred_resolution_rewrites_exact_vidmoly_to():
    episode = make_episode(
        {
            "lien:1": EXACT,
            "lien:2": NON_EXACT[0],
            "lien:3": NON_EXACT[1],
            "lien:4": NON_EXACT[2],
        }
    )
    assert list(episode.consume_player(["VOSTFR"])) == [NORMALIZED, *NON_EXACT]
    assert episode.best(["VOSTFR"]) == NORMALIZED


async def test_async_deferred_resolution_rewrites_exact_vidmoly_to():
    episode = make_episode(
        {
            "lien:1": "https://VIDMOLY.TO.:8443/embed/abc",
            "lien:2": NON_EXACT[0],
            "lien:3": NON_EXACT[1],
        }
    )
    urls = [url async for url in episode.aconsume_player(["VOSTFR"])]
    assert urls == ["https://vidmoly.net:8443/embed/abc", *NON_EXACT[:2]]


def test_direct_players_rewrite_trailing_root_dot():
    players = Players(["https://VIDMOLY.TO.:8443/embed/abc"])
    assert list(players) == ["https://vidmoly.net:8443/embed/abc"]


def test_sync_prefer_vidmoly_to_ranks_normalized_player_first():
    episode = make_episode({"lien:1": "https://slow.test/1", "lien:2": EXACT})
    urls = list(episode.consume_player(["VOSTFR"], prefer_players=["vidmoly.to"]))
    assert urls == [NORMALIZED, "https://slow.test/1"]


@pytest.mark.parametrize("prefer", ["vidmoly.to", "vidmoly.net", "VIDMOLY.TO."])
async def test_async_prefer_either_spelling_ranks_normalized_first(prefer):
    episode = make_episode({"lien:1": "https://slow.test/1", "lien:2": EXACT})
    urls = [
        url
        async for url in episode.aconsume_player(["VOSTFR"], prefer_players=[prefer])
    ]
    assert urls == [NORMALIZED, "https://slow.test/1"]


@pytest.mark.parametrize("ban", ["vidmoly.to", "vidmoly.net", "VIDMOLY.TO."])
def test_sync_ban_either_spelling_drops_normalized_player(ban):
    episode = make_episode({"lien:1": EXACT, "lien:2": "https://other.test/2"})
    urls = list(episode.consume_player(["VOSTFR"], ban_players=[ban]))
    assert urls == ["https://other.test/2"]


@pytest.mark.parametrize("ban", ["vidmoly.to", "vidmoly.net", "VIDMOLY.TO."])
async def test_async_ban_either_spelling_drops_normalized_player(ban):
    streaming = make_episode({"lien:1": EXACT, "lien:2": "https://other.test/2"})
    urls = [url async for url in streaming.aconsume_player(["VOSTFR"], [ban])]
    assert urls == ["https://other.test/2"]

    preferring = make_episode({"lien:1": EXACT, "lien:2": "https://other.test/2"})
    urls = [
        url
        async for url in preferring.aconsume_player(
            ["VOSTFR"], [ban], prefer_players=["other.test"]
        )
    ]
    assert urls == ["https://other.test/2"]


async def test_ban_vidmoly_to_keeps_non_exact_hostnames():
    episode = make_episode(
        {
            "lien:1": EXACT,
            "lien:2": NON_EXACT[0],
            "lien:3": NON_EXACT[1],
        }
    )
    urls = [url async for url in episode.aconsume_player(["VOSTFR"], ["vidmoly.to"])]
    assert urls == NON_EXACT[:2]
    sync_urls = list(episode.consume_player(["VOSTFR"], ban_players=["vidmoly.net"]))
    assert sync_urls == NON_EXACT[:2]


def test_sync_resolution_dedupes_after_normalization():
    episode = make_episode(
        {
            "lien:1": "https://vidmoly.to/embed/abc",
            "lien:2": "https://vidmoly.net/embed/abc",
        }
    )
    assert list(episode.consume_player(["VOSTFR"])) == ["https://vidmoly.net/embed/abc"]


async def test_async_resolution_dedupes_after_normalization():
    episode = make_episode(
        {
            "lien:1": "https://vidmoly.net/embed/abc",
            "lien:2": "https://vidmoly.to/embed/abc",
        }
    )
    urls = [url async for url in episode.aconsume_player(["VOSTFR"])]
    assert urls == ["https://vidmoly.net/embed/abc"]


def test_mutated_direct_players_normalized_in_sort_and_filter():
    players = Players(["https://other.test/1"])
    players.append("https://vidmoly.to/embed/abc")
    assert players.sort_and_filter([], []) == [
        "https://other.test/1",
        "https://vidmoly.net/embed/abc",
    ]
    assert players.sort_and_filter([], ["vidmoly.to"]) == ["https://other.test/1"]
    assert players.sort_and_filter(["vidmoly.to"], []) == [
        "https://vidmoly.net/embed/abc",
        "https://other.test/1",
    ]
