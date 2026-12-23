"""Tour 3 vague 3 point 14: docs/examples/display (audit finding 14).

The coverage comment carried a dated percentage, the RSS example
doubled the channel link slash and froze every enclosure as
``image/jpeg`` with a fabricated ``length="0"``, ``fancy_name`` ended
with a space when only VOSTFR was present, and catalogue flags came
from a set, so their order was not deterministic.
"""

import importlib.util
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Self, get_args

import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.episode import Episode, Languages, Players
from anime_sama_api.langs import Lang, flags
from anime_sama_api.top_level import EpisodeRelease

ROOT = Path(__file__).resolve().parents[1]


def load_rss() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "example_new_episodes_rss_point14",
        ROOT / "examples" / "new_episodes_rss.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_coverage_comment_has_no_dated_percentage() -> None:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "91.88" not in text
    assert "fail_under = 85" in text


def test_episode_fancy_name_vostfr_only_has_no_trailing_space() -> None:
    episode = Episode(
        Languages(vostfr=Players(["https://a.test/1"])), _name="Episode 1"
    )
    assert episode.fancy_name == "Episode 1"


def test_episode_fancy_name_keeps_flag() -> None:
    episode = Episode(Languages(vf=Players(["https://a.test/1"])), _name="Episode 1")
    assert episode.fancy_name == f"Episode 1 {flags['VF']}"


def make_release(language: Lang) -> EpisodeRelease:
    return EpisodeRelease(
        page_url="https://example.test/catalogue/alpha/",
        image_url="https://example.test/img.png",
        series_name="Alpha",
        types=("Anime",),
        language=language,
        episode_name="Episode 1",
        timestamp=datetime(2026, 12, 19, 17, 48),
    )


def test_release_fancy_name_vostfr_only_has_no_trailing_space() -> None:
    assert make_release("VOSTFR").fancy_name == "Alpha - Episode 1"
    assert make_release("VF").fancy_name == f"Alpha - Episode 1 {flags['VF']}"


def test_catalogue_flags_follow_lang_order() -> None:
    catalogue = Catalogue(
        "https://example.test/catalogue/alpha/",
        name="Alpha",
        languages=set(get_args(Lang)),
    )
    expected = " ".join(flags[lang] for lang in get_args(Lang) if lang != "VOSTFR")
    assert catalogue.fancy_name == f"Alpha {expected}"


@pytest.mark.parametrize(
    ("image_url", "expected_type"),
    [
        ("https://example.test/img.jpg", "image/jpeg"),
        ("https://example.test/img.jpeg?x=1", "image/jpeg"),
        ("https://example.test/img.PNG", "image/png"),
        ("https://example.test/img.webp", "image/webp"),
        ("https://example.test/img.gif", None),
        ("https://example.test/img", None),
    ],
)
def test_rss_enclosure_type_from_extension_and_no_fabricated_length(
    image_url: str, expected_type: str | None
) -> None:
    enclosure = ET.fromstring(load_rss().enclosure(image_url))
    assert enclosure.get("url") == image_url
    assert enclosure.get("type") == expected_type
    assert enclosure.get("length") is None


@pytest.mark.parametrize("site_url", ["https://example.test/", "https://example.test"])
async def test_rss_channel_link_has_single_trailing_slash(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    site_url: str,
) -> None:
    module = load_rss()

    class FakeAnimeSama:
        def __init__(self, url: str) -> None:
            self.url = url

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def new_episodes(self) -> list[EpisodeRelease]:
            return []

    async def fake_find_site_url() -> str:
        return site_url

    monkeypatch.setattr(module, "AnimeSama", FakeAnimeSama)
    monkeypatch.setattr(module, "find_site_url", fake_find_site_url)
    await module.main()
    channel = ET.fromstring(capsys.readouterr().out).find("channel")
    assert channel is not None
    assert channel.findtext("link") == "https://example.test/"
