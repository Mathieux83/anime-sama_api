"""Tour 2 vague 3 finding 17: root exports and async/sync parity.

``EpisodeRelease``, ``LinkError`` and ``RateLimitedError`` are part of
the public surface (``new_episodes()`` returns the first, player
resolution raises the other two), so they must be importable from the
package root like the other public names. ``Episode.aconsume_player``
must accept ``prefer_players`` like its synchronous twin
``consume_player``; it is keyword-only so the existing positional
``ban_players`` argument keeps its meaning.
"""

import inspect

import anime_sama_api
from anime_sama_api import EpisodeRelease, LinkError, RateLimitedError
from anime_sama_api.episode import Episode, Languages, Players
from anime_sama_api.link_resolver import (
    LinkError as ResolverLinkError,
)
from anime_sama_api.link_resolver import (
    RateLimitedError as ResolverRateLimitedError,
)
from anime_sama_api.top_level import EpisodeRelease as TopLevelEpisodeRelease
from tests.helpers import make_episode

OUTCOMES = {
    "lien:11": "https://slow.test/11",
    "lien:12": "https://fast.test/12",
    "lien:13": "https://banned.test/13",
}


def test_episode_release_is_root_export():
    assert EpisodeRelease is TopLevelEpisodeRelease
    assert "EpisodeRelease" in anime_sama_api.__all__


def test_link_errors_are_root_exports():
    assert LinkError is ResolverLinkError
    assert RateLimitedError is ResolverRateLimitedError
    assert "LinkError" in anime_sama_api.__all__
    assert "RateLimitedError" in anime_sama_api.__all__
    assert issubclass(RateLimitedError, LinkError)


def test_aconsume_player_signature_matches_sync_names():
    sync_names = set(inspect.signature(Episode.consume_player).parameters)
    async_params = inspect.signature(Episode.aconsume_player).parameters
    assert {"prefer_languages", "prefer_players", "ban_players"} <= sync_names
    assert {"prefer_languages", "prefer_players", "ban_players"} <= set(async_params)
    # Keyword-only: inserting it positionally would silently turn an
    # existing positional ban_players list into preferred players.
    assert async_params["prefer_players"].kind is inspect.Parameter.KEYWORD_ONLY


async def test_aconsume_player_prefer_and_ban_match_sync():
    episode = make_episode(dict(OUTCOMES))
    sync_urls = list(
        episode.consume_player(
            ["VOSTFR"], prefer_players=["fast.test"], ban_players=["banned.test"]
        )
    )
    async_urls = [
        url
        async for url in episode.aconsume_player(
            ["VOSTFR"], prefer_players=["fast.test"], ban_players=["banned.test"]
        )
    ]
    assert async_urls == sync_urls == ["https://fast.test/12", "https://slow.test/11"]


async def test_aconsume_player_prefer_players_only():
    episode = make_episode(dict(OUTCOMES))
    urls = [
        url
        async for url in episode.aconsume_player(
            ["VOSTFR"], prefer_players=["banned.test", "fast.test"]
        )
    ]
    assert urls == [
        "https://banned.test/13",
        "https://fast.test/12",
        "https://slow.test/11",
    ]


async def test_aconsume_player_positional_ban_players_still_bans():
    episode = make_episode(dict(OUTCOMES))
    urls = [url async for url in episode.aconsume_player(["VOSTFR"], ["banned.test"])]
    assert urls == ["https://slow.test/11", "https://fast.test/12"]


async def test_aconsume_player_prefer_players_on_direct_urls():
    episode = Episode(
        Languages(
            {
                "vostfr": Players(
                    [
                        "https://slow.test/11",
                        "https://fast.test/12",
                        "https://banned.test/13",
                    ]
                )
            }
        ),
        _name="Episode 1",
    )
    sync_urls = list(
        episode.consume_player(
            ["VOSTFR"], prefer_players=["fast.test"], ban_players=["banned.test"]
        )
    )
    async_urls = [
        url
        async for url in episode.aconsume_player(
            ["VOSTFR"], prefer_players=["fast.test"], ban_players=["banned.test"]
        )
    ]
    assert async_urls == sync_urls
    assert async_urls[0] == "https://fast.test/12"
    assert "https://banned.test/13" not in async_urls
