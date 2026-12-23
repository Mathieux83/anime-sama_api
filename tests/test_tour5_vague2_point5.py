"""Tour 5 vague 2 point 5: sync/async ``prefer_players`` parity for VF.

VF is served by three site language IDs (``vf``, ``vf1``, ``vf2``).
The async path regroups every candidate of a display language
before ranking by preferred hostname, so a preferred host found
only under ``vf2`` outranks a non-preferred host under ``vf``.
The synchronous ``consume_player`` ranked each ``LangId`` list
separately, so the same episode yielded a different order
depending on the API used. With ``prefer_players`` set, the sync
path must collect every ``LangId`` of a language before ranking;
without it, URLs must keep streaming one ``Players`` list at a
time (the next ``LangId`` is not resolved before the current
one is exhausted).
"""

from typing import cast

from anime_sama_api.episode import DeferredPlayers, Episode, Languages, Players
from anime_sama_api.link_resolver import LinkResolver
from tests.helpers import FakeResolver


async def test_sync_prefer_players_ranks_across_vf_lang_ids_like_async():
    episode = Episode(
        Languages(
            {
                "vf": Players(["https://slow.test/vf"]),
                # Players swaps its first two URLs on construction.
                "vf1": Players(["https://other.test/vf1", "https://fast.test/vf1"]),
                "vf2": Players(["https://fast.test/vf2", "https://banned.test/vf2"]),
            }
        ),
        _name="Episode 1",
    )
    sync_urls = list(
        episode.consume_player(
            ["VF"],
            prefer_players=["fast.test", "other.test"],
            ban_players=["banned.test"],
        )
    )
    async_urls = [
        url
        async for url in episode.aconsume_player(
            ["VF"],
            prefer_players=["fast.test", "other.test"],
            ban_players=["banned.test"],
        )
    ]
    assert (
        sync_urls
        == async_urls
        == [
            "https://fast.test/vf1",
            "https://fast.test/vf2",
            "https://other.test/vf1",
            "https://slow.test/vf",
        ]
    )


async def test_sync_prefer_players_collects_deferred_vf_before_ranking():
    fake = FakeResolver(
        {
            "lien:0": "https://slow.test/0",
            "lien:1": "https://slow.test/1",
            "lien:2": "https://other.test/2",
            "lien:3": "https://fast.test/3",
            "lien:4": "https://fast.test/4",
            # Duplicate of lien:1, served by another LangId.
            "lien:5": "https://slow.test/1",
            "lien:6": "https://banned.test/6",
        }
    )
    resolver = cast(LinkResolver, fake)
    episode = Episode(
        Languages(
            {
                "vf": DeferredPlayers(["lien:1"], resolver),
                "vf1": DeferredPlayers(["lien:2", "lien:3"], resolver),
                "vf2": DeferredPlayers(["lien:4", "lien:5", "lien:6"], resolver),
                "vostfr": DeferredPlayers(["lien:0"], resolver),
            }
        ),
        _name="Episode 1",
    )
    stream = episode.consume_player(
        ["VF"],
        prefer_players=["fast.test", "other.test"],
        ban_players=["banned.test"],
    )
    first = next(stream)
    # Every VF LangId is resolved before ranking; the VOSTFR
    # fallback language is not touched yet.
    assert fake.calls == ["lien:1", "lien:2", "lien:3", "lien:4", "lien:5", "lien:6"]
    sync_urls = [first, *stream]
    async_urls = [
        url
        async for url in episode.aconsume_player(
            ["VF"],
            prefer_players=["fast.test", "other.test"],
            ban_players=["banned.test"],
        )
    ]
    assert (
        sync_urls
        == async_urls
        == [
            "https://fast.test/3",
            "https://fast.test/4",
            "https://other.test/2",
            "https://slow.test/1",
            "https://slow.test/0",
        ]
    )


def test_sync_without_prefer_players_streams_lang_id_by_lang_id():
    fake = FakeResolver(
        {
            "lien:1": "https://slow.test/1",
            "lien:2": "https://fast.test/2",
            "lien:3": "https://other.test/3",
        }
    )
    resolver = cast(LinkResolver, fake)
    episode = Episode(
        Languages(
            {
                "vf": DeferredPlayers(["lien:1"], resolver),
                "vf1": DeferredPlayers(["lien:2"], resolver),
                "vf2": DeferredPlayers(["lien:3"], resolver),
            }
        ),
        _name="Episode 1",
    )
    stream = episode.consume_player(["VF"], ban_players=["banned.test"])
    assert next(stream) == "https://slow.test/1"
    # No prefer_players: vf1/vf2 are not resolved before vf is
    # exhausted, even with ban_players set.
    assert fake.calls == ["lien:1"]
    assert list(stream) == ["https://fast.test/2", "https://other.test/3"]
    assert fake.calls == ["lien:1", "lien:2", "lien:3"]
