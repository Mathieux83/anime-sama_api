"""Vague 2 point 15: the shipped examples must actually work.

The RSS example emitted unescaped XML, an unstable ``__hash__`` guid,
ISO dates instead of RFC 822 and never closed its client; the catalogue
scan ran on import, allowed 100 concurrent requests and let one failure
kill the whole scan; the CLI debug runner swallowed ``main()``'s exit
code. Fakes replace the network: no test here touches the live site.
"""

import asyncio
import importlib.util
import runpy
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from types import ModuleType
from typing import ClassVar, Self
from zoneinfo import ZoneInfo

import pytest

import anime_sama_api
from anime_sama_api.top_level import EpisodeRelease

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
SITE_URL = "https://example.test/?a=1&b=<x>"

RELEASE = EpisodeRelease(
    page_url="https://example.test/anime?a=1&b=<2>",
    image_url='https://example.test/img.jpg?x=1&y="2"',
    series_name='A & B <Test> "Q"',
    types=("Anime",),
    language="VOSTFR",
    episode_name="Episode 1 & <2>",
    timestamp=datetime(2026, 12, 19, 17, 48),
)


class FakeAnimeSama:
    instances: ClassVar[list["FakeAnimeSama"]] = []
    releases: ClassVar[list[EpisodeRelease]] = []
    catalogues: ClassVar[list[object]] = []

    def __init__(self, url: str) -> None:
        self.url = url
        self.closed = False
        FakeAnimeSama.instances.append(self)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.closed = True

    async def new_episodes(self) -> list[EpisodeRelease]:
        return list(FakeAnimeSama.releases)

    async def all_catalogues(self) -> list[object]:
        return list(FakeAnimeSama.catalogues)


def load_example(
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    *,
    releases: list[EpisodeRelease] | None = None,
    catalogues: list[object] | None = None,
) -> tuple[ModuleType, list[bool]]:
    FakeAnimeSama.instances = []
    FakeAnimeSama.releases = releases or []
    FakeAnimeSama.catalogues = catalogues or []
    calls: list[bool] = []

    async def fake_find_site_url() -> str:
        calls.append(True)
        return SITE_URL

    monkeypatch.setattr(anime_sama_api, "AnimeSama", FakeAnimeSama)
    monkeypatch.setattr(anime_sama_api, "find_site_url", fake_find_site_url)
    spec = importlib.util.spec_from_file_location(
        f"example_{Path(filename).stem}", EXAMPLES / filename
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, calls


async def run_rss(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> tuple[str, FakeAnimeSama]:
    module, _ = load_example(monkeypatch, "new_episodes_rss.py", releases=[RELEASE])
    await module.main()
    return capsys.readouterr().out, FakeAnimeSama.instances[-1]


async def test_rss_is_escaped_xml_with_stable_guid_and_rfc822_dates(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    output, _ = await run_rss(monkeypatch, capsys)
    channel = ET.fromstring(output).find("channel")
    assert channel is not None
    assert channel.findtext("title") == f"{SITE_URL} new episodes"
    assert channel.findtext("link") == f"{SITE_URL}/"
    build_date = parsedate_to_datetime(channel.findtext("lastBuildDate") or "")
    assert build_date.tzinfo is not None
    assert abs((datetime.now(UTC) - build_date).total_seconds()) < 60

    item = channel.find("item")
    assert item is not None
    assert item.findtext("title") == f"New release for {RELEASE.series_name}"
    assert item.findtext("description") == RELEASE.fancy_name
    assert item.findtext("link") == RELEASE.page_url
    assert item.findtext("guid") == (
        f"{RELEASE.page_url}#{RELEASE.language}#{RELEASE.episode_name}"
    )
    pub_date_text = item.findtext("pubDate") or ""
    assert pub_date_text.endswith("+0100")
    assert parsedate_to_datetime(pub_date_text) == RELEASE.timestamp.replace(
        tzinfo=ZoneInfo("Europe/Paris")
    )
    enclosure = item.find("enclosure")
    assert enclosure is not None
    assert enclosure.get("url") == RELEASE.image_url

    again, _ = await run_rss(monkeypatch, capsys)
    again_item = ET.fromstring(again).find("channel/item")
    assert again_item is not None
    assert again_item.findtext("guid") == item.findtext("guid")


async def test_rss_closes_its_client(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, client = await run_rss(monkeypatch, capsys)
    assert client.closed


class FakeCatalogue:
    def __init__(self, index: int, tracker: dict, *, fail: bool = False) -> None:
        self.index = index
        self.tracker = tracker
        self.fail = fail

    async def state(self) -> str:
        self.tracker["closed_seen"].append(FakeAnimeSama.instances[-1].closed)
        self.tracker["active"] += 1
        self.tracker["max_active"] = max(
            self.tracker["max_active"], self.tracker["active"]
        )
        try:
            await asyncio.sleep(0.02)
            if self.fail:
                raise RuntimeError("boom")
            return f"state-{self.index}"
        finally:
            self.tracker["active"] -= 1


def test_scan_does_not_run_on_import(monkeypatch: pytest.MonkeyPatch) -> None:
    _, calls = load_example(monkeypatch, "scan_catalogue.py")
    assert calls == []
    assert FakeAnimeSama.instances == []


async def test_scan_caps_concurrency_at_5_and_isolates_failures(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module, _ = load_example(monkeypatch, "scan_catalogue.py")
    tracker: dict = {"active": 0, "max_active": 0, "closed_seen": []}
    FakeAnimeSama.catalogues = [
        FakeCatalogue(index, tracker, fail=index == 3) for index in range(12)
    ]

    await module.async_main()

    output = capsys.readouterr().out
    assert tracker["max_active"] == 5
    assert tracker["closed_seen"] == [False] * 12
    assert FakeAnimeSama.instances[-1].closed
    for index in range(12):
        if index != 3:
            assert f"state-{index}" in output
    assert "boom" in output


def test_run_cli_propagates_main_exit_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(anime_sama_api, "main", lambda: 7)
    with pytest.raises(SystemExit) as excinfo:
        runpy.run_path(
            str(EXAMPLES / "run_cli_(for_debugging).py"), run_name="__main__"
        )
    assert excinfo.value.code == 7
