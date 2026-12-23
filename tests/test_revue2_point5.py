"""Revue 2 point 5: RSS enclosure, ConfigError export, downloader typo.

The RSS example emitted an ``<enclosure>`` for every release, even when
``image_url`` was empty or not an http(s) URL, which feed readers cannot
use. ``ConfigError`` could only be imported from the CLI internals, so
programmatic users had no public name to catch. The downloader's fatal
message read "wasn't handle".
"""

import importlib.util
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import ClassVar, Self

import pytest

import anime_sama_api
from anime_sama_api.cli import config as config_module
from anime_sama_api.top_level import EpisodeRelease

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


class FakeAnimeSama:
    releases: ClassVar[list[EpisodeRelease]] = []

    def __init__(self, url: str) -> None:
        self.url = url

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def new_episodes(self) -> list[EpisodeRelease]:
        return list(FakeAnimeSama.releases)


async def rss_enclosure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    image_url: str,
) -> ET.Element | None:
    FakeAnimeSama.releases = [
        EpisodeRelease(
            page_url="https://example.test/anime",
            image_url=image_url,
            series_name="Series",
            types=("Anime",),
            language="VOSTFR",
            episode_name="Episode 1",
            timestamp=datetime(2026, 12, 19, 17, 48),
        )
    ]

    async def fake_find_site_url() -> str:
        return "https://example.test"

    monkeypatch.setattr(anime_sama_api, "AnimeSama", FakeAnimeSama)
    monkeypatch.setattr(anime_sama_api, "find_site_url", fake_find_site_url)
    spec = importlib.util.spec_from_file_location(
        "example_new_episodes_rss", EXAMPLES / "new_episodes_rss.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    await module.main()
    item = ET.fromstring(capsys.readouterr().out).find("channel/item")
    assert item is not None
    return item.find("enclosure")


@pytest.mark.parametrize(
    "image_url",
    [
        "",
        "   ",
        "/img.jpg",
        "img.jpg",
        "//example.test/img.jpg",
        "javascript:alert(1)",
        "data:image/jpeg;base64,AAAA",
        "ftp://example.test/img.jpg",
        "https://",
        "https:///img.jpg",
        "https://example.test/img .jpg",
    ],
)
async def test_rss_omits_enclosure_without_http_image_url(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    image_url: str,
) -> None:
    assert await rss_enclosure(monkeypatch, capsys, image_url) is None


@pytest.mark.parametrize(
    ("image_url", "expected"),
    [
        ("http://example.test/img.jpg", "http://example.test/img.jpg"),
        (
            "https://example.test/img.jpg?x=1&y=2",
            "https://example.test/img.jpg?x=1&y=2",
        ),
        ("  https://example.test/img.jpg  ", "https://example.test/img.jpg"),
        ("HTTPS://example.test/img.jpg", "HTTPS://example.test/img.jpg"),
    ],
)
async def test_rss_keeps_enclosure_for_http_image_url(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    image_url: str,
    expected: str,
) -> None:
    enclosure = await rss_enclosure(monkeypatch, capsys, image_url)
    assert enclosure is not None
    assert enclosure.get("url") == expected


def test_config_error_is_exported_from_package_root() -> None:
    from anime_sama_api import ConfigError

    assert ConfigError is config_module.ConfigError
    assert "ConfigError" in anime_sama_api.__all__
    assert issubclass(ConfigError, ValueError)


def test_config_error_root_export_is_documented() -> None:
    for name in ("README.md", "CHANGELOG.md"):
        assert "from anime_sama_api import ConfigError" in (ROOT / name).read_text(
            encoding="utf-8"
        ), name


def test_downloader_fatal_message_is_grammatical() -> None:
    source = (ROOT / "anime_sama_api/cli/downloader.py").read_text(encoding="utf-8")
    assert "wasn't handle." not in source
    assert "wasn't handled." in source
