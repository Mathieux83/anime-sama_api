"""Player selection, vidmoly normalization, and language handling.

Covers prefer/ban player ranking and filtering on the sync and async
paths, exact-hostname ``vidmoly.to``/``vidmoly.net`` rewriting for direct and deferred
players, unknown language IDs, and languages whose episode names are
empty, unreadable, or mismatched with their player rows.
"""

import json
import logging
from typing import cast

import httpx
import pytest

from anime_sama_api.episode import (
    DeferredPlayers,
    Episode,
    Languages,
    Players,
    candidates_for,
)
from anime_sama_api.langs import LangId
from anime_sama_api.link_resolver import LinkResolver
from anime_sama_api.season import EpisodeDataUnavailableError, Season
from tests.helpers import FakeResolver, make_episode

# An unknown language ID must not crash episode access.

# Not a real LangId: cast, because the runtime value is the point.
UNKNOWN = cast(LangId, "vxx")


def test_unknown_lang_id_dropped_at_construction_with_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.episode"):
        languages = Languages(
            {
                "vostfr": Players(["https://a.test/1"]),
                UNKNOWN: Players(["https://b.test/2"]),
            }
        )

    assert list(languages) == ["vostfr"]
    assert "vxx" in caplog.text
    # Both former KeyError sites work on the filtered mapping.
    assert list(languages.availables) == ["VOSTFR"]
    episode = Episode(languages)
    refs = [ref for _lang, _players, ref in candidates_for(episode, ["VOSTFR"])]
    assert refs == ["https://a.test/1"]


def test_unknown_lang_id_kwarg_dropped_with_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.episode"):
        languages = Languages(
            vostfr=Players(["https://a.test/1"]),
            vxx=Players(["https://b.test/2"]),
        )

    assert list(languages) == ["vostfr"]
    assert "vxx" in caplog.text


def test_only_unknown_lang_id_leaves_empty_languages(caplog):
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.episode"):
        languages = Languages({UNKNOWN: Players(["https://b.test/2"])})

    assert languages == {}
    assert "vxx" in caplog.text
    assert languages.availables == {}


# Vidmoly rewriting must touch the exact hostname only.


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://vidmoly.to/embed/abc", "https://vidmoly.biz/embed/abc"),
        ("https://vidmoly.net/embed/abc", "https://vidmoly.biz/embed/abc"),
        (
            "https://vidmoly.to/embed/vidmoly.to?next=vidmoly.to#vidmoly.to",
            "https://vidmoly.biz/embed/vidmoly.to?next=vidmoly.to#vidmoly.to",
        ),
        ("https://vidmoly.to:8443/embed/abc", "https://vidmoly.biz:8443/embed/abc"),
        ("https://VIDMOLY.TO/embed/abc", "https://vidmoly.biz/embed/abc"),
        ("https://VIDMOLY.NET./embed/abc", "https://vidmoly.biz/embed/abc"),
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
        "https://vidmoly.biz/embed/abc",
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
        "https://vidmoly.biz/1",
        "https://vidmoly.biz/3",
    ]


# Ban_players normalization parity.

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


# Sync/async ``prefer_players`` parity for VF.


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


# Deferred vidmoly.to/vidmoly.net must become vidmoly.biz.

EXACT = "https://vidmoly.to/embed/abc?next=vidmoly.to#vidmoly.to"
NORMALIZED = "https://vidmoly.biz/embed/abc?next=vidmoly.to#vidmoly.to"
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
    assert urls == ["https://vidmoly.biz:8443/embed/abc", *NON_EXACT[:2]]


def test_direct_players_rewrite_trailing_root_dot():
    players = Players(["https://VIDMOLY.TO.:8443/embed/abc"])
    assert list(players) == ["https://vidmoly.biz:8443/embed/abc"]


def test_sync_prefer_vidmoly_to_ranks_normalized_player_first():
    episode = make_episode({"lien:1": "https://slow.test/1", "lien:2": EXACT})
    urls = list(episode.consume_player(["VOSTFR"], prefer_players=["vidmoly.to"]))
    assert urls == [NORMALIZED, "https://slow.test/1"]


@pytest.mark.parametrize(
    "prefer", ["vidmoly.to", "vidmoly.net", "vidmoly.biz", "VIDMOLY.TO."]
)
async def test_async_prefer_either_spelling_ranks_normalized_first(prefer):
    episode = make_episode({"lien:1": "https://slow.test/1", "lien:2": EXACT})
    urls = [
        url
        async for url in episode.aconsume_player(["VOSTFR"], prefer_players=[prefer])
    ]
    assert urls == [NORMALIZED, "https://slow.test/1"]


@pytest.mark.parametrize(
    "ban", ["vidmoly.to", "vidmoly.net", "vidmoly.biz", "VIDMOLY.TO."]
)
def test_sync_ban_either_spelling_drops_normalized_player(ban):
    episode = make_episode({"lien:1": EXACT, "lien:2": "https://other.test/2"})
    urls = list(episode.consume_player(["VOSTFR"], ban_players=[ban]))
    assert urls == ["https://other.test/2"]


@pytest.mark.parametrize(
    "ban", ["vidmoly.to", "vidmoly.net", "vidmoly.biz", "VIDMOLY.TO."]
)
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
    assert list(episode.consume_player(["VOSTFR"])) == ["https://vidmoly.biz/embed/abc"]


async def test_async_resolution_dedupes_after_normalization():
    episode = make_episode(
        {
            "lien:1": "https://vidmoly.net/embed/abc",
            "lien:2": "https://vidmoly.to/embed/abc",
        }
    )
    urls = [url async for url in episode.aconsume_player(["VOSTFR"])]
    assert urls == ["https://vidmoly.biz/embed/abc"]


def test_mutated_direct_players_normalized_in_sort_and_filter():
    players = Players(["https://other.test/1"])
    players.append("https://vidmoly.to/embed/abc")
    assert players.sort_and_filter([], []) == [
        "https://other.test/1",
        "https://vidmoly.biz/embed/abc",
    ]
    assert players.sort_and_filter([], ["vidmoly.to"]) == ["https://other.test/1"]
    assert players.sort_and_filter(["vidmoly.to"], []) == [
        "https://vidmoly.biz/embed/abc",
        "https://other.test/1",
    ]


# Name/player count mismatch is not silent.

SEASON_URL = "https://example.test/catalogue/test/saison1/"
VALID_NAMES = "<script>resetListe();\n\tfinirListe(1);\n}</script>"
EMPTY_NAMES = "<script>resetListe();\n\t}\n</script>"


def make_html(refs, names_script=VALID_NAMES):
    return (
        '<script data-source="bdd">'
        f"var eps1 = {json.dumps(refs)};"
        'var epsJeton = "fixture-token";var epsOrdreFinal = true;</script>'
        + names_script
    )


def names_script(calls):
    return f"<script>resetListe();\n\t{calls}\n}}</script>"


def make_handler(pages):
    def handler(request):
        language = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        if language in pages:
            return httpx.Response(200, text=pages[language])
        return httpx.Response(404)

    return handler


async def fetch_episodes(pages):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(make_handler(pages))
    ) as client:
        return await Season(SEASON_URL, client=client).episodes()


@pytest.mark.asyncio
async def test_empty_names_with_players_alone_raise():
    pages = {"vostfr": make_html(["lien:101", "lien:102"], EMPTY_NAMES)}

    with pytest.raises(EpisodeDataUnavailableError) as excinfo:
        await fetch_episodes(pages)

    assert SEASON_URL + "vostfr/" in str(excinfo.value)


@pytest.mark.asyncio
async def test_empty_names_language_skipped_others_kept(caplog):
    pages = {
        "vf": make_html([f"lien:{300 + n}" for n in range(12)], EMPTY_NAMES),
        "vostfr": make_html(["lien:101", "lien:102"]),
    }

    with caplog.at_level(logging.WARNING, logger="anime_sama_api.season"):
        episodes = await fetch_episodes(pages)

    # The dropped language neither contributes nor pads the kept names.
    assert [episode.name for episode in episodes] == ["Episode 1", "Episode 2"]
    assert [set(episode.languages) for episode in episodes] == [
        {"vostfr"},
        {"vostfr"},
    ]
    assert "skipped" in caplog.text
    assert SEASON_URL + "vf/" in caplog.text


@pytest.mark.asyncio
async def test_fewer_names_than_player_rows_warns_with_both_counts(caplog):
    pages = {
        "vostfr": make_html(
            ["lien:101", "lien:102", "lien:103"],
            names_script("creerListe(1, 1);"),
        )
    }

    with caplog.at_level(logging.WARNING, logger="anime_sama_api.season"):
        episodes = await fetch_episodes(pages)

    assert [episode.name for episode in episodes] == ["Episode 1"]
    assert list(episodes[0].languages["vostfr"]) == ["lien:101"]
    assert SEASON_URL + "vostfr/" in caplog.text
    assert "1 episode names" in caplog.text
    assert "3 player rows" in caplog.text


@pytest.mark.asyncio
async def test_more_names_than_player_rows_warns_with_both_counts(caplog):
    pages = {
        "vostfr": make_html(
            ["lien:101"],
            names_script(
                "newSPF('Special A');newSPF('Special B');newSPF('Special C');"
            ),
        )
    }

    with caplog.at_level(logging.WARNING, logger="anime_sama_api.season"):
        episodes = await fetch_episodes(pages)

    assert [episode.name for episode in episodes] == ["Special A"]
    assert list(episodes[0].languages["vostfr"]) == ["lien:101"]
    assert SEASON_URL + "vostfr/" in caplog.text
    assert "3 episode names" in caplog.text
    assert "1 player rows" in caplog.text


# Unreadable episode names isolate one language.

SEASON_URL_UNREADABLE_NAMES = "https://example.test/catalogue/test/saison1/"
VALID_NAMES_UNREADABLE_NAMES = "<script>resetListe();\n\tfinirListe(1);\n}</script>"
MISSING_NAMES = ""
MALFORMED_NAMES = "<script>resetListe();\n\tfonctionInconnue(1, 2);\n}</script>"
EMPTY_NAMES_UNREADABLE_NAMES = "<script>resetListe();\n\t}\n</script>"


def make_html_unreadable_names(refs, names_script=VALID_NAMES_UNREADABLE_NAMES):
    return (
        '<script data-source="bdd">'
        f"var eps1 = {json.dumps(refs)};"
        'var epsJeton = "fixture-token";var epsOrdreFinal = true;</script>'
        + names_script
    )


def make_handler_unreadable_names(pages):
    def handler(request):
        language = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        if language in pages:
            return httpx.Response(200, text=pages[language])
        return httpx.Response(404)

    return handler


async def fetch_episodes_unreadable_names(pages):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(make_handler_unreadable_names(pages))
    ) as client:
        return await Season(SEASON_URL_UNREADABLE_NAMES, client=client).episodes()


@pytest.mark.asyncio
@pytest.mark.parametrize("faulty_names", [MISSING_NAMES, MALFORMED_NAMES])
async def test_unreadable_names_language_skipped_others_kept(faulty_names, caplog):
    pages = {
        "vf": make_html_unreadable_names(["lien:301", "lien:302"], faulty_names),
        "vqc": make_html_unreadable_names(["lien:401", "lien:402"]),
        "vostfr": make_html_unreadable_names(["lien:101", "lien:102"]),
    }

    with caplog.at_level(logging.WARNING, logger="anime_sama_api.season"):
        episodes = await fetch_episodes_unreadable_names(pages)

    assert [episode.name for episode in episodes] == ["Episode 1", "Episode 2"]
    assert [set(episode.languages) for episode in episodes] == [
        {"vqc", "vostfr"},
        {"vqc", "vostfr"},
    ]
    assert list(episodes[0].languages["vostfr"]) == ["lien:101"]
    assert list(episodes[1].languages["vqc"]) == ["lien:402"]
    assert "skipped" in caplog.text
    assert SEASON_URL_UNREADABLE_NAMES + "vf/" in caplog.text


@pytest.mark.asyncio
async def test_faulty_language_does_not_pad_kept_names():
    pages = {
        "vf": make_html_unreadable_names(
            [f"lien:{300 + n}" for n in range(12)], MISSING_NAMES
        ),
        "vostfr": make_html_unreadable_names(["lien:101", "lien:102"]),
    }

    episodes = await fetch_episodes_unreadable_names(pages)

    assert [episode.name for episode in episodes] == ["Episode 1", "Episode 2"]


@pytest.mark.asyncio
async def test_all_languages_unreadable_names_still_raise():
    pages = {
        "vf": make_html_unreadable_names(["lien:301", "lien:302"], MISSING_NAMES),
        "vostfr": make_html_unreadable_names(["lien:101", "lien:102"], MALFORMED_NAMES),
    }

    with pytest.raises(EpisodeDataUnavailableError) as excinfo:
        await fetch_episodes_unreadable_names(pages)

    assert SEASON_URL_UNREADABLE_NAMES + "vf/" in str(excinfo.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "other_page",
    [
        make_html_unreadable_names([]),
        make_html_unreadable_names(
            ["lien:101", "lien:102"], EMPTY_NAMES_UNREADABLE_NAMES
        ),
    ],
)
async def test_unreadable_names_raise_when_other_language_contributes_nothing(
    other_page,
):
    pages = {
        "vf": make_html_unreadable_names(["lien:301", "lien:302"], MISSING_NAMES),
        "vostfr": other_page,
    }

    with pytest.raises(EpisodeDataUnavailableError) as excinfo:
        await fetch_episodes_unreadable_names(pages)

    assert SEASON_URL_UNREADABLE_NAMES + "vf/" in str(excinfo.value)
