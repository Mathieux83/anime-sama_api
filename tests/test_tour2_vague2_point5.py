"""Tour 2 vague 2 point 5: unreadable episode names isolate one language.

A language page with usable bdd data but no readable ``resetListe``
names block (missing, or an unknown/malformed call) used to abort
``Season.episodes()`` for every language, even when another language
was fully usable -- unlike pages without bdd data, which are already
skipped with a warning. The faulty language is now skipped with a
warning and the usable languages are kept; the error only propagates
when no language can contribute episodes.
"""

import json
import logging

import httpx
import pytest

from anime_sama_api.season import EpisodeDataUnavailableError, Season

SEASON_URL = "https://example.test/catalogue/test/saison1/"
VALID_NAMES = "<script>resetListe();\n\tfinirListe(1);\n}</script>"
MISSING_NAMES = ""
MALFORMED_NAMES = "<script>resetListe();\n\tfonctionInconnue(1, 2);\n}</script>"
EMPTY_NAMES = "<script>resetListe();\n\t}\n</script>"


def make_html(refs, names_script=VALID_NAMES):
    return (
        '<script data-source="bdd">'
        f"var eps1 = {json.dumps(refs)};"
        'var epsJeton = "fixture-token";var epsOrdreFinal = true;</script>'
        + names_script
    )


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
@pytest.mark.parametrize("faulty_names", [MISSING_NAMES, MALFORMED_NAMES])
async def test_unreadable_names_language_skipped_others_kept(faulty_names, caplog):
    pages = {
        "vf": make_html(["lien:301", "lien:302"], faulty_names),
        "vqc": make_html(["lien:401", "lien:402"]),
        "vostfr": make_html(["lien:101", "lien:102"]),
    }

    with caplog.at_level(logging.WARNING, logger="anime_sama_api.season"):
        episodes = await fetch_episodes(pages)

    assert [episode.name for episode in episodes] == ["Episode 1", "Episode 2"]
    assert [set(episode.languages) for episode in episodes] == [
        {"vqc", "vostfr"},
        {"vqc", "vostfr"},
    ]
    assert list(episodes[0].languages["vostfr"]) == ["lien:101"]
    assert list(episodes[1].languages["vqc"]) == ["lien:402"]
    assert "skipped" in caplog.text
    assert SEASON_URL + "vf/" in caplog.text


@pytest.mark.asyncio
async def test_faulty_language_does_not_pad_kept_names():
    pages = {
        "vf": make_html([f"lien:{300 + n}" for n in range(12)], MISSING_NAMES),
        "vostfr": make_html(["lien:101", "lien:102"]),
    }

    episodes = await fetch_episodes(pages)

    assert [episode.name for episode in episodes] == ["Episode 1", "Episode 2"]


@pytest.mark.asyncio
async def test_all_languages_unreadable_names_still_raise():
    pages = {
        "vf": make_html(["lien:301", "lien:302"], MISSING_NAMES),
        "vostfr": make_html(["lien:101", "lien:102"], MALFORMED_NAMES),
    }

    with pytest.raises(EpisodeDataUnavailableError) as excinfo:
        await fetch_episodes(pages)

    assert SEASON_URL + "vf/" in str(excinfo.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "other_page",
    [
        make_html([]),
        make_html(["lien:101", "lien:102"], EMPTY_NAMES),
    ],
)
async def test_unreadable_names_raise_when_other_language_contributes_nothing(
    other_page,
):
    pages = {
        "vf": make_html(["lien:301", "lien:302"], MISSING_NAMES),
        "vostfr": other_page,
    }

    with pytest.raises(EpisodeDataUnavailableError) as excinfo:
        await fetch_episodes(pages)

    assert SEASON_URL + "vf/" in str(excinfo.value)
