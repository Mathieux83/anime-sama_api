"""Vague 3 point 19: lean cuts keep behaviour, dead surface is gone."""

import dataclasses
from typing import get_args

import httpx
import pytest

from anime_sama_api import utils
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli import internal_player
from anime_sama_api.cli.error_handling import Reaction, how_to_react, reaction_to
from anime_sama_api.langs import FlagId, flagid2lang
from anime_sama_api.link_resolver import LinkResolver
from anime_sama_api.season import SeasonLangPage


def test_dead_surface_removed():
    assert not hasattr(internal_player, "play_episode")
    assert not hasattr(internal_player, "PlayableEpisode")
    assert callable(internal_player.play_url)
    assert not hasattr(utils, "split_and_strip")
    assert not hasattr(utils, "filter_literal")
    assert utils.is_Literal is utils.is_literal
    fields = [f.name for f in dataclasses.fields(SeasonLangPage)]
    assert fields == ["lang_id", "html"]
    assert "pal" not in get_args(FlagId)
    assert set(flagid2lang) == set(get_args(FlagId))
    assert "crash" not in get_args(Reaction)
    assert "crash" not in how_to_react
    assert reaction_to("anything unknown") == ""
    assert not isinstance(LinkResolver.__dict__.get("data"), property)


async def test_catalogue_accessors_unchanged():
    page = (
        '<p id="synopsisText">Syn <b>opsis</b></p>'
        "<div>Actualit\u00e9 : <span>News line</span></div>"
        "<span><strong>Correspondance :</strong> ep 1</span>"
        '<dl class="oe-infos">'
        "<dt>Statut</dt><dd>En cours</dd>"
        "<dt>Diffusion</dt><dd>1999</dd>"
        "<dt>\u00c9pisodes</dt><dd>1180</dd>"
        "<dt>Chapitres</dt><dd>42</dd>"
        "<dt>Auteur</dt><dd>Eiichirou Oda</dd>"
        "<dt>Studio</dt><dd>Toei Animation</dd></dl>"
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=page))
    async with httpx.AsyncClient(transport=transport) as client:
        catalogue = Catalogue("https://example.test/catalogue/one/", client=client)
        assert await catalogue.state() == "En cours"
        assert await catalogue.year() == 1999
        assert await catalogue.episode_count() == 1180
        assert await catalogue.creator() == "Eiichirou Oda"
        assert await catalogue.studio() == "Toei Animation"
        assert await catalogue.news() == "News line"
        assert await catalogue.synopsis() == "Syn opsis"
        assert await catalogue.correspondence() == "ep 1"
        with pytest.warns(DeprecationWarning, match="chapter_count is deprecated"):
            assert await catalogue.chapter_count() == 42
