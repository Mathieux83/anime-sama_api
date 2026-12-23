"""Tour 3 vague 2 point 6: name/player count mismatch is not silent.

``zip(names, players_list)`` in ``_extend_episodes`` used to truncate
silently: a ``resetListe`` block with no call returned no names and
``episodes()`` returned ``[]`` despite player rows, and one name for
three player rows dropped two rows without a trace. Empty names with
players now isolate the language like unreadable names (error when no
language contributes); a count mismatch warns naming both counts and
pairs only the first ``min(names, rows)`` entries -- no invented
episode names for extra rows, no player-less episodes for extra
names.
"""

import json
import logging

import httpx
import pytest

from anime_sama_api.season import EpisodeDataUnavailableError, Season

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
