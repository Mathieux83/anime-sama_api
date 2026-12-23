"""Tour 2 vague 2 point 9: API aliasing (audit-tour-2 finding 9).

Mutable collections handed to / returned from the public API were
shared by reference: mutating a caller's set changed a ``Catalogue``,
mutating a returned episode's players corrupted the ``Season`` cache
for the next call, ``hash(Episode)`` raised despite ``frozen=True``,
and an unknown language crashed ``fancy_name`` with a bare KeyError.
"""

import json
from typing import Any, cast

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.episode import DeferredPlayers, Episode, Languages, Players
from anime_sama_api.season import Season

CATALOGUE_URL = "https://example.test/catalogue/test/"
SEASON_URL = "https://example.test/catalogue/test/saison1/"
LANG_COUNT = 9


def test_catalogue_constructor_copies_collections():
    alternative_names = ["Alt"]
    genres = ["Action"]
    types = {"Anime"}
    languages = {"VF"}
    catalogue = Catalogue(
        CATALOGUE_URL,
        name="Test",
        alternative_names=alternative_names,
        genres=genres,
        types=cast(Any, types),
        languages=cast(Any, languages),
    )
    alternative_names.append("Injected")
    genres.clear()
    types.add("Film")
    languages.add("VOSTFR")
    assert list(catalogue.alternative_names) == ["Alt"]
    assert list(catalogue.genres) == ["Action"]
    assert catalogue.types == {"Anime"}
    assert catalogue.languages == {"VF"}
    catalogue.genres.append("Drama")
    catalogue.languages.add("VCN")
    assert genres == []
    assert languages == {"VF", "VOSTFR"}


def test_catalogue_unknown_language_is_a_clear_error():
    with pytest.raises(ValueError, match="Unknown catalogue language.*'XX'"):
        Catalogue(CATALOGUE_URL, languages=cast(Any, {"XX"}))
    catalogue = Catalogue(CATALOGUE_URL, name="Test", languages={"VF"})
    catalogue.languages.add(cast(Any, "XX"))
    with pytest.raises(ValueError, match="Unknown catalogue language.*'XX'"):
        _ = catalogue.fancy_name


def test_languages_constructor_copies_players():
    players = Players(["https://a.test/1", "https://b.test/2"])
    source = {"vostfr": players}
    languages = Languages(cast(Any, source))
    players.append("https://c.test/3")
    source.clear()
    assert list(languages["vostfr"]) == ["https://b.test/2", "https://a.test/1"]
    languages["vostfr"].append("https://d.test/4")
    assert "https://d.test/4" not in players


def test_episode_copies_languages_and_is_hashable():
    players = Players(["https://a.test/1", "https://b.test/2"])
    languages = Languages(vostfr=players)
    episode = Episode(
        languages,
        series_name="Test",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )
    players.clear()
    languages.clear()
    assert list(episode.languages["vostfr"]) == [
        "https://b.test/2",
        "https://a.test/1",
    ]
    twin = Episode(
        Languages(vostfr=Players(["https://a.test/1", "https://b.test/2"])),
        series_name="Test",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )
    assert episode == twin
    assert hash(episode) == hash(twin)
    assert len({episode, twin}) == 1
    before = hash(episode)
    episode.languages["vostfr"].append("https://c.test/3")
    assert hash(episode) == before


def test_episode_fancy_name_unknown_language_is_a_clear_error():
    episode = Episode(Languages(vostfr=Players(["https://a.test/1"])), _name="Ep 1")
    dict.__setitem__(episode.languages, "xx", Players(["https://a.test/2"]))
    with pytest.raises(ValueError, match="Unknown language id.*'xx'"):
        _ = episode.fancy_name


def make_html():
    declarations = [
        f"var eps1 = {json.dumps(['lien:101', 'lien:102'])};",
        'var epsJeton = "fixture-token";',
        "var epsOrdreFinal = true;",
    ]
    return (
        '<script data-source="bdd">'
        + "".join(declarations)
        + "</script>"
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


def make_season(requests):
    def handler(request):
        requests.append(request.url.path)
        if request.url.path.endswith("/vostfr/"):
            return httpx.Response(200, text=make_html())
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client, Season(SEASON_URL, client=client)


@pytest.mark.asyncio
async def test_season_cache_survives_mutating_returned_pages():
    requests = []
    client, season = make_season(requests)
    async with client:
        pages = await season.get_all_pages()
        pages[0].html = "corrupted"
        pages[0].lang_id = cast(Any, "vf")
        pages.clear()
        again = await season.get_all_pages()
        assert [page.lang_id for page in again] == ["vostfr"]
        assert "lien:101" in again[0].html
        assert len(requests) == LANG_COUNT


@pytest.mark.asyncio
async def test_season_cache_survives_mutating_returned_episodes():
    requests = []
    client, season = make_season(requests)
    async with client:
        episodes = await season.episodes()
        assert isinstance(episodes[0].languages["vostfr"], DeferredPlayers)
        episodes[0].languages["vostfr"].append("lien:999")
        episodes[0].languages.clear()
        episodes.clear()
        again = await season.episodes()
        assert [list(e.languages["vostfr"]) for e in again] == [
            ["lien:101"],
            ["lien:102"],
        ]
        assert len(requests) == LANG_COUNT
