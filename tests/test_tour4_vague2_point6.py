"""Tour 4 vague 2 point 6: ban_players normalization parity.

``ban_players`` entries are stripped and lowercased by the sync path
and by the async path when ``prefer_players`` is set (both go through
``_sort_and_filter``), but the async streaming path (no prefer)
compared the raw entries against the lowercased URL hostname, so a
ban like ``" B.TEST "`` was silently ignored there.
"""

from tests.helpers import make_episode

OUTCOMES = {
    "lien:11": "https://a.test/11",
    "lien:12": "https://b.test/12",
}
BAN = [" B.TEST "]


async def test_aconsume_ban_normalized_without_prefer():
    episode = make_episode(dict(OUTCOMES))
    urls = [url async for url in episode.aconsume_player(["VOSTFR"], BAN)]
    assert urls == ["https://a.test/11"]


async def test_aconsume_ban_normalized_with_prefer():
    episode = make_episode(dict(OUTCOMES))
    urls = [
        url
        async for url in episode.aconsume_player(
            ["VOSTFR"], BAN, prefer_players=["a.test"]
        )
    ]
    assert urls == ["https://a.test/11"]


def test_consume_ban_normalized_sync():
    episode = make_episode(dict(OUTCOMES))
    urls = list(episode.consume_player(["VOSTFR"], ban_players=BAN))
    assert urls == ["https://a.test/11"]
