"""Revue 1 point 6: lean cuts and standards, behaviour unchanged."""

import logging
from pathlib import Path

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli import config as config_module
from anime_sama_api.cli import downloader
from anime_sama_api.season import Season

ROOT = Path(__file__).resolve().parent.parent


def _source(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_lean_surface_removed():
    assert not hasattr(Season, "_get_players_from")
    catalogue = _source("anime_sama_api/catalogue.py")
    assert catalogue.count("seasons: skipping") == 1
    assert "must not be empty" not in _source("anime_sama_api/cli/config.py")
    assert "session.downloads.update(me, site=" not in _source(
        "anime_sama_api/cli/downloader.py"
    )


def test_standards_literals_and_imports():
    catalogue = _source("anime_sama_api/catalogue.py")
    assert "\\u00" not in catalogue
    assert "\\x27" not in catalogue
    assert "Actualité" in catalogue
    assert hasattr(downloader, "sha1")
    downloader_source = _source("anime_sama_api/cli/downloader.py")
    assert "    from hashlib import" not in downloader_source
    assert 'getattr(config, "show_players"' not in downloader_source


async def test_seasons_still_skip_non_relative_links(caplog):
    page = (
        '<script>panneauAnime("Saison 1", "saison1/vostfr");'
        'panneauAnime("Piege absolu", "https://evil.test/saison9/vostfr");'
        'panneauAnime("Piege chemin", "/catalogue/other/saison9/vostfr");'
        'panneauAnime("Piege parent", "../other/saison9/vostfr");'
        'panneauAnime("Piege js", "javascript:alert(1)/vostfr");'
        'panneauAnime("Saison 2", "saison2/vf");</script>'
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=page))
    async with httpx.AsyncClient(transport=transport) as client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/", name="Alpha", client=client
        )
        with caplog.at_level(logging.WARNING):
            seasons = await catalogue.seasons()
    assert [(season.name, season.url) for season in seasons] == [
        ("Saison 1", "https://example.test/catalogue/alpha/saison1/"),
        ("Saison 2", "https://example.test/catalogue/alpha/saison2/"),
    ]
    assert caplog.text.count("skipping") == 4


def test_empty_prefer_languages_still_rejected():
    with pytest.raises(config_module.ConfigError, match="prefer_languages"):
        config_module._normalize_languages([])
