"""Synchronous API on deferred players: best()/consume_player() resolve.

The seam under test is the public sync surface (``DeferredPlayers``
``sort_and_filter``, ``Episode.best``/``consume_player``). The resolver
double mirrors the ``LinkResolver.resolve`` contract: it returns a URL
string, or raises ``LinkError``/``RateLimitedError``/``httpx.HTTPError``.
"""

import asyncio
from typing import cast

import httpx
import pytest
from httpx import HTTPError

from anime_sama_api.episode import DeferredPlayers, Episode, Languages
from anime_sama_api.link_resolver import LinkError, LinkResolver, RateLimitedError
from anime_sama_api.top_level import AnimeSama
from tests.helpers import FakeResolver, make_episode


def test_deferred_sort_and_filter_resolves_references():
    resolver = cast(
        LinkResolver,
        FakeResolver(
            {"lien:11": "https://video.test/11", "lien:12": "https://video.test/12"}
        ),
    )
    players = DeferredPlayers(["lien:11", "lien:12"], resolver)
    assert players.sort_and_filter([], []) == [
        "https://video.test/11",
        "https://video.test/12",
    ]


def test_episode_best_resolves_deferred_players_sync():
    episode = make_episode(
        {"lien:11": "https://video.test/11", "lien:12": "https://video.test/12"}
    )
    assert episode.best(["VOSTFR"]) == "https://video.test/11"


def test_episode_consume_player_yields_resolved_urls_in_order():
    episode = make_episode(
        {"lien:11": "https://video.test/11", "lien:12": "https://video.test/12"}
    )
    assert list(episode.consume_player(["VOSTFR"])) == [
        "https://video.test/11",
        "https://video.test/12",
    ]


def test_sync_resolution_applies_prefer_and_ban_on_resolved_urls():
    episode = make_episode(
        {
            "lien:11": "https://slow.test/11",
            "lien:12": "https://fast.test/12",
            "lien:13": "https://banned.test/13",
        }
    )
    urls = list(
        episode.consume_player(
            ["VOSTFR"], prefer_players=["fast.test"], ban_players=["banned.test"]
        )
    )
    assert urls == ["https://fast.test/12", "https://slow.test/11"]


def test_sync_resolution_skips_failed_reference(caplog):
    episode = make_episode(
        {"lien:11": LinkError("absent"), "lien:12": "https://video.test/12"}
    )
    with caplog.at_level("WARNING", logger="anime_sama_api.episode"):
        assert episode.best(["VOSTFR"]) == "https://video.test/12"
    assert "lien:11" in caplog.text


def test_sync_resolution_skips_http_error_reference():
    episode = make_episode(
        {"lien:11": HTTPError("boom"), "lien:12": "https://video.test/12"}
    )
    assert list(episode.consume_player(["VOSTFR"])) == ["https://video.test/12"]


def test_sync_resolution_all_references_fail_best_is_none():
    episode = make_episode(
        {"lien:11": LinkError("absent"), "lien:12": LinkError("absent")}
    )
    assert episode.best(["VOSTFR"]) is None
    assert list(episode.consume_player(["VOSTFR"])) == []


def test_sync_resolution_propagates_rate_limited():
    episode = make_episode(
        {"lien:11": RateLimitedError("429"), "lien:12": "https://video.test/12"}
    )
    with pytest.raises(RateLimitedError):
        episode.best(["VOSTFR"])


def test_sync_resolution_dedupes_preserving_order():
    episode = make_episode(
        {
            "lien:11": "https://video.test/same",
            "lien:12": "https://video.test/other",
            "lien:13": "https://video.test/same",
        }
    )
    assert list(episode.consume_player(["VOSTFR"])) == [
        "https://video.test/same",
        "https://video.test/other",
    ]


def test_sync_api_inside_running_loop():
    episode = make_episode(
        {"lien:11": "https://video.test/11", "lien:12": "https://video.test/12"}
    )

    async def call_sync_api_from_coroutine():
        return episode.best(["VOSTFR"]), list(episode.consume_player(["VOSTFR"]))

    best, urls = asyncio.run(call_sync_api_from_coroutine())
    assert best == "https://video.test/11"
    assert urls == ["https://video.test/11", "https://video.test/12"]


def test_sync_api_inside_running_loop_propagates_rate_limited():
    episode = make_episode({"lien:11": RateLimitedError("429")})

    async def call_sync_api_from_coroutine():
        return episode.best(["VOSTFR"])

    with pytest.raises(RateLimitedError):
        asyncio.run(call_sync_api_from_coroutine())


def test_sync_best_falls_back_to_next_language_when_first_fails():
    vostfr = cast(LinkResolver, FakeResolver({"lien:11": LinkError("absent")}))
    vf = cast(LinkResolver, FakeResolver({"lien:21": "https://video.test/vf21"}))
    episode = Episode(
        Languages(
            {
                "vostfr": DeferredPlayers(["lien:11"], vostfr),
                "vf": DeferredPlayers(["lien:21"], vf),
            }
        ),
        series_name="Test",
        season_name="Saison 1",
        _name="Episode 1",
    )
    assert episode.best(["VOSTFR", "VF"]) == "https://video.test/vf21"
    assert list(episode.consume_player(["VOSTFR", "VF"])) == ["https://video.test/vf21"]


def test_sync_best_falls_back_to_next_language_when_first_is_empty():
    vostfr = cast(LinkResolver, FakeResolver({"lien:11": ""}))
    vf = cast(LinkResolver, FakeResolver({"lien:21": "https://video.test/vf21"}))
    episode = Episode(
        Languages(
            {
                "vostfr": DeferredPlayers(["lien:11"], vostfr),
                "vf": DeferredPlayers(["lien:21"], vf),
            }
        ),
        series_name="Test",
        season_name="Saison 1",
        _name="Episode 1",
    )
    assert episode.best(["VOSTFR", "VF"]) == "https://video.test/vf21"


def _bdd_page_handler(calls: list[str]):
    page = (
        '<script data-source="bdd">var eps1=["lien:11","lien:12"];'
        ' var epsJeton="token"; var epsOrdreFinal=true;</script>'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/lien.php":
            identifier = request.url.params["l"]
            return httpx.Response(200, json={"u": f"https://video.test/{identifier}"})
        return httpx.Response(200, text=page)

    return handler


def _mock_client(calls: list[str]) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(_bdd_page_handler(calls)),
        base_url="https://example.test",
    )


def test_sync_resolution_with_real_link_resolver():
    original_calls: list[str] = []
    fresh_calls: list[str] = []
    fresh_clients: list[httpx.AsyncClient] = []

    def client_factory() -> httpx.AsyncClient:
        client = _mock_client(fresh_calls)
        fresh_clients.append(client)
        return client

    client = _mock_client(original_calls)
    resolver = LinkResolver(
        client, "https://example.test/saison1/vostfr/", client_factory=client_factory
    )
    episode = Episode(
        Languages({"vostfr": DeferredPlayers(["lien:11", "lien:12"], resolver)}),
        _name="Episode 1",
    )
    assert list(episode.consume_player(["VOSTFR"])) == [
        "https://video.test/11",
        "https://video.test/12",
    ]
    # The bridge resolved through a fresh client, never the original.
    assert original_calls == []
    assert fresh_calls
    assert fresh_clients[0].is_closed
    assert not client.is_closed


async def test_sync_bridge_isolates_original_client_under_running_loop():
    original_calls: list[str] = []
    fresh_calls: list[str] = []
    fresh_clients: list[httpx.AsyncClient] = []

    def client_factory() -> httpx.AsyncClient:
        client = _mock_client(fresh_calls)
        fresh_clients.append(client)
        return client

    client = _mock_client(original_calls)
    resolver = LinkResolver(
        client, "https://example.test/saison1/vostfr/", client_factory=client_factory
    )
    episode = Episode(
        Languages({"vostfr": DeferredPlayers(["lien:11", "lien:12"], resolver)}),
        _name="Episode 1",
    )

    best = episode.best(["VOSTFR"])

    assert best == "https://video.test/11"
    # The bridge ran in a worker loop: it must not have touched the
    # original client (bound to this loop) nor closed it.
    assert original_calls == []
    assert fresh_calls
    assert fresh_clients[0].is_closed
    assert not client.is_closed

    # The original client stays usable from this loop afterwards.
    urls = [url async for url in episode.aconsume_player(["VOSTFR"])]
    assert urls == ["https://video.test/11", "https://video.test/12"]
    assert original_calls
    await client.aclose()


@pytest.mark.live
async def test_sync_bridge_under_running_loop_live(live_site_url, live_catalogues):
    """Live: best() in a coroutine, then async reuse + close stay clean."""
    async with AnimeSama(site_url=live_site_url) as api:
        catalogues = await api.search("gumball")
        catalogue = next(c for c in catalogues if c == live_catalogues.gumball)
        seasons = await catalogue.seasons()
        episodes = await seasons[0].episodes()
        episode = episodes[0]

        best = episode.best(["VOSTFR"])
        assert best is not None
        assert best.startswith("http")

        urls = [url async for url in episode.aconsume_player(["VOSTFR"])]
        assert urls
    # __aexit__ closed the shared client: reaching this line means
    # aclose() did not raise "Event loop is closed".
