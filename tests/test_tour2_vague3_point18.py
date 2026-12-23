"""Tour 2 finding 18: the examples must not emit invalid XML or hide failures.

``html.escape`` does not remove characters that are illegal in XML 1.0
(C0 controls other than tab/LF/CR, lone surrogates, U+FFFE/U+FFFF), so a
series name carrying one made the RSS example produce unparseable XML.
The catalogue scan isolated per-catalogue failures but still exited 0,
so a caller could not tell a partial scan from a complete one.
"""

import importlib.util
import runpy
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import ClassVar, Self

import pytest

import anime_sama_api
from anime_sama_api.top_level import EpisodeRelease

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
SITE_URL = "https://example.test/\x05"

RELEASE = EpisodeRelease(
    page_url="https://example.test/a\x01b?x=1&y=2",
    image_url="https://example.test/img\x02.jpg",
    series_name="A\x00B\x08C\x0bD\x0cE\x0eF\x1fG\ufffeH\uffffI\ud800J\tK",
    types=("Anime",),
    language="VOSTFR\x04",  # ty: ignore[invalid-argument-type]
    episode_name="Episode\x03 1",
    timestamp=datetime(2026, 12, 19, 17, 48),
)


class FakeCatalogue:
    def __init__(self, index: int, *, fail: bool = False) -> None:
        self.index = index
        self.fail = fail

    async def state(self) -> str:
        if self.fail:
            raise RuntimeError("boom")
        return f"state-{self.index}"


class FakeAnimeSama:
    releases: ClassVar[list[EpisodeRelease]] = []
    catalogues: ClassVar[list[FakeCatalogue]] = []

    def __init__(self, url: str) -> None:
        self.url = url

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def new_episodes(self) -> list[EpisodeRelease]:
        return list(FakeAnimeSama.releases)

    async def all_catalogues(self) -> list[FakeCatalogue]:
        return list(FakeAnimeSama.catalogues)


def install_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    releases: list[EpisodeRelease] | None = None,
    catalogues: list[FakeCatalogue] | None = None,
) -> None:
    FakeAnimeSama.releases = releases or []
    FakeAnimeSama.catalogues = catalogues or []

    async def fake_find_site_url() -> str:
        return SITE_URL

    monkeypatch.setattr(anime_sama_api, "AnimeSama", FakeAnimeSama)
    monkeypatch.setattr(anime_sama_api, "find_site_url", fake_find_site_url)


def load_example(monkeypatch: pytest.MonkeyPatch, filename: str, **fakes) -> ModuleType:
    install_fakes(monkeypatch, **fakes)
    spec = importlib.util.spec_from_file_location(
        f"example_{Path(filename).stem}", EXAMPLES / filename
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_rss_strips_xml_invalid_control_characters(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = load_example(monkeypatch, "new_episodes_rss.py", releases=[RELEASE])
    await module.main()
    output = capsys.readouterr().out

    assert not [
        char
        for char in output
        if (ord(char) < 0x20 and char not in "\t\n\r")
        or 0xD800 <= ord(char) <= 0xDFFF
        or ord(char) in (0xFFFE, 0xFFFF)
    ]
    channel = ET.fromstring(output).find("channel")
    assert channel is not None
    assert channel.findtext("title") == "https://example.test/ new episodes"
    item = channel.find("item")
    assert item is not None
    assert item.findtext("title") == "New release for ABCDEFGHIJ\tK"
    assert item.findtext("link") == "https://example.test/ab?x=1&y=2"
    assert item.findtext("guid") == "https://example.test/ab?x=1&y=2#VOSTFR#Episode 1"
    enclosure = item.find("enclosure")
    assert enclosure is not None
    assert enclosure.get("url") == "https://example.test/img.jpg"


async def test_scan_returns_nonzero_when_a_catalogue_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = load_example(
        monkeypatch,
        "scan_catalogue.py",
        catalogues=[FakeCatalogue(0), FakeCatalogue(1, fail=True)],
    )
    assert await module.async_main() == 1
    output = capsys.readouterr().out
    assert "state-0" in output
    assert "boom" in output


async def test_scan_returns_zero_when_every_catalogue_succeeds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = load_example(
        monkeypatch,
        "scan_catalogue.py",
        catalogues=[FakeCatalogue(0), FakeCatalogue(1)],
    )
    assert await module.async_main() == 0
    assert "state-1" in capsys.readouterr().out


def test_scan_script_exits_nonzero_when_a_catalogue_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fakes(
        monkeypatch,
        catalogues=[FakeCatalogue(0), FakeCatalogue(1, fail=True)],
    )
    with pytest.raises(SystemExit) as excinfo:
        runpy.run_path(str(EXAMPLES / "scan_catalogue.py"), run_name="__main__")
    assert excinfo.value.code == 1
