"""CLI, configuration, local files, and examples.

Covers the missing-[cli]-extra fallback, control characters and size
limits in local config/cache files, symlink-safe local writes, ordinary
CLI and playback error handling, display-name and flag ordering, and the
RSS and scan examples (valid XML, enclosure rules, failure exit codes).
"""

import asyncio
import importlib
import importlib.util
import json
import logging
import runpy
import sys
import threading
import tomllib
import types
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any, ClassVar, Self, cast, get_args

import pytest

import anime_sama_api
import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api import top_level
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli import __main__ as cli_main
from anime_sama_api.cli import config as config_module
from anime_sama_api.cli import (
    internal_player,
    play_menu,
)
from anime_sama_api.cli.downloader import download
from anime_sama_api.cli.error_handling import ydl_log_filter
from anime_sama_api.cli.internal_player import PlayerLaunchError
from anime_sama_api.episode import Episode, Languages, Players
from anime_sama_api.langs import Lang, flags
from anime_sama_api.top_level import EpisodeRelease, _read_cached_site_url
from tests.helpers import RecordingConsole, make_config, make_episode

# Only a missing [cli] extra may trigger the fallback.


def _reload_blocking(monkeypatch: pytest.MonkeyPatch, blocked: str) -> None:
    # Drop the cached downloader so reloading the package really re-runs
    # ``from .cli.downloader import ...``; a None entry in sys.modules
    # makes importing ``blocked`` raise ModuleNotFoundError(name=blocked).
    monkeypatch.delitem(sys.modules, "anime_sama_api.cli.downloader", raising=False)
    monkeypatch.setitem(sys.modules, blocked, None)
    importlib.reload(anime_sama_api)


def _restore(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    importlib.reload(anime_sama_api)


@pytest.mark.parametrize("blocked", ["rich", "yt_dlp"])
def test_missing_cli_extra_dependency_installs_fallback(
    monkeypatch: pytest.MonkeyPatch, blocked: str
) -> None:
    try:
        _reload_blocking(monkeypatch, blocked)
        with pytest.raises(anime_sama_api.CliExtraMissingError):
            anime_sama_api.download(cast(anime_sama_api.Episode, object()), Path("."))
        assert anime_sama_api.main([]) == 1
    finally:
        _restore(monkeypatch)


def test_other_missing_module_is_reraised(monkeypatch: pytest.MonkeyPatch) -> None:
    # An internal module vanishing is a bug, not a missing [cli] extra:
    # it must surface with its own name instead of installing the stubs.
    try:
        with pytest.raises(ModuleNotFoundError) as excinfo:
            _reload_blocking(monkeypatch, "anime_sama_api.cli.config")
        assert excinfo.value.name == "anime_sama_api.cli.config"
    finally:
        _restore(monkeypatch)


def test_import_error_from_downloader_is_reraised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A downloader that exists but no longer provides the expected names
    # (e.g. a renamed function) raises ImportError, not ModuleNotFoundError:
    # that is a bug and must propagate too.
    broken = types.ModuleType("anime_sama_api.cli.downloader")
    monkeypatch.setitem(sys.modules, "anime_sama_api.cli.downloader", broken)
    try:
        with pytest.raises(ImportError, match="cannot import name 'download'"):
            importlib.reload(anime_sama_api)
    finally:
        _restore(monkeypatch)


# Control characters in config values.

CONTROL_CHARS = "".join(chr(code) for code in [*range(0x20), 0x7F])


def test_rendered_config_round_trips_control_characters() -> None:
    values = config_module._default_user_values()
    values["download_path"] = f"C:/dl{CONTROL_CHARS}end"
    values["internal_player_command"] = [f"mpv{CONTROL_CHARS}"]
    rendered = config_module._render_user_config(values)
    parsed = tomllib.loads(rendered)
    assert parsed["download_path"] == values["download_path"]
    assert parsed["internal_player_command"] == values["internal_player_command"]


def test_migration_with_del_survives_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    system_dir = tmp_path / "system-config"
    system_dir.mkdir()
    system_file = system_dir / "config.toml"
    # Legacy file (no config_version): download_path carries a DEL
    # written as the TOML escape, plus a non-default kept setting.
    system_file.write_bytes(b'download_path = "C:/dl\\u007Fend"\ndownload = false\n')
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )

    first = config_module._load_user_config()
    assert first["download_path"] == "C:/dl\x7fend"
    assert first["download"] is False

    # The migrated file must be readable as-is: a second load keeps
    # the same values instead of backing up and resetting them.
    second = config_module._load_user_config()
    assert second == first
    backups = sorted(system_dir.glob("config.toml.bak-*"))
    assert len(backups) == 1  # only the one-shot migration backup


# The examples must not emit invalid XML or hide failures.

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


# Docs/examples/display.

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


# RSS enclosure, ConfigError export, downloader typo.

ROOT_RSS_ENCLOSURE = Path(__file__).resolve().parents[1]
EXAMPLES_RSS_ENCLOSURE = ROOT_RSS_ENCLOSURE / "examples"


class FakeAnimeSamaRssEnclosure:
    releases: ClassVar[list[EpisodeRelease]] = []

    def __init__(self, url: str) -> None:
        self.url = url

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def new_episodes(self) -> list[EpisodeRelease]:
        return list(FakeAnimeSamaRssEnclosure.releases)


async def rss_enclosure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    image_url: str,
) -> ET.Element | None:
    FakeAnimeSamaRssEnclosure.releases = [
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

    monkeypatch.setattr(anime_sama_api, "AnimeSama", FakeAnimeSamaRssEnclosure)
    monkeypatch.setattr(anime_sama_api, "find_site_url", fake_find_site_url)
    spec = importlib.util.spec_from_file_location(
        "example_new_episodes_rss", EXAMPLES_RSS_ENCLOSURE / "new_episodes_rss.py"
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
        assert "from anime_sama_api import ConfigError" in (
            ROOT_RSS_ENCLOSURE / name
        ).read_text(encoding="utf-8"), name


def test_downloader_fatal_message_is_grammatical() -> None:
    source = (ROOT_RSS_ENCLOSURE / "anime_sama_api/cli/downloader.py").read_text(
        encoding="utf-8"
    )
    assert "wasn't handle." not in source
    assert "wasn't handled." in source


# Ordinary errors must not dump a traceback.


@pytest.mark.parametrize(
    "error",
    [
        OSError("No space left on device"),
        ValueError("Invalid episode_path: outside download_path"),
    ],
)
def test_main_returns_1_without_traceback_on_ordinary_error(
    monkeypatch: pytest.MonkeyPatch, error: Exception
):
    async def failing() -> bool:
        raise error

    recording = RecordingConsole()
    monkeypatch.setattr(cli_main, "console", recording)
    monkeypatch.setattr(cli_main, "async_main", failing)
    monkeypatch.setattr(cli_main, "install_clean_prompts", lambda: None)

    assert cli_main.main([]) == 1
    assert str(error) in recording.text()
    assert "Traceback" not in recording.text()


def test_open_silent_process_wraps_permission_error(
    monkeypatch: pytest.MonkeyPatch,
):
    def denied_popen(command: list[str], **kwargs: Any) -> None:
        raise PermissionError("Permission denied")

    monkeypatch.setattr(internal_player.subprocess, "Popen", denied_popen)

    with pytest.raises(PlayerLaunchError) as excinfo:
        internal_player.open_silent_process(["mpv", "https://video.test/1"])

    assert "mpv" in str(excinfo.value)
    assert "Permission denied" in str(excinfo.value)


def _ydl_record(level: int, msg: object) -> logging.LogRecord:
    return logging.LogRecord(
        name="yt_dlp",
        level=level,
        pathname="yt_dlp/YoutubeDL.py",
        lineno=1,
        msg=msg,
        args=(),
        exc_info=None,
    )


@pytest.mark.parametrize(
    ("level", "msg", "expected"),
    [
        (logging.WARNING, 12345, True),
        (
            logging.WARNING,
            Exception("Falling back on generic information extractor"),
            False,
        ),
        (logging.ERROR, 12345, True),
        (
            logging.ERROR,
            Exception("[Errno 61] Connection refused"),
            False,
        ),
    ],
)
def test_ydl_log_filter_tolerates_non_str_msg(level: int, msg: object, expected: bool):
    assert ydl_log_filter(_ydl_record(level, msg)) is expected


def test_download_returns_false_on_disk_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    class DiskFullYoutubeDL:
        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

        def download(self, urls: list[str]) -> int:
            raise OSError("No space left on device")

    monkeypatch.setattr(downloader_module, "YoutubeDL", DiskFullYoutubeDL)
    episode = Episode(
        Languages(vostfr=Players(["https://player.example/video-1"])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )

    assert download(episode, tmp_path) is False


# Cancelling playback must not orphan the player.


class HangingPlayer:
    """Fake external player: ``wait()`` blocks until terminate/kill."""

    def __init__(self, *, ignore_terminate: bool = False) -> None:
        self.ignore_terminate = ignore_terminate
        self.started = threading.Event()
        self.terminated = threading.Event()
        self.finished = threading.Event()
        self.events: list[str] = []
        self.returncode: int | None = None

    def wait(self) -> int:
        self.started.set()
        self.finished.wait()
        assert self.returncode is not None
        return self.returncode

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.events.append("terminate")
        self.terminated.set()
        if not self.ignore_terminate:
            self.returncode = -15
            self.finished.set()

    def kill(self) -> None:
        self.events.append("kill")
        self.returncode = -9
        self.finished.set()


async def _wait_event(event: threading.Event) -> None:
    await asyncio.wait_for(asyncio.to_thread(event.wait), timeout=5)


async def test_cancelling_play_episode_terminates_player_before_propagating(
    monkeypatch: pytest.MonkeyPatch,
):
    player = HangingPlayer()
    monkeypatch.setattr(internal_player, "open_silent_process", lambda command: player)
    monkeypatch.setattr(
        config_module, "config", make_config(["fake-player"]), raising=False
    )
    episode = make_episode({"lien:11": "https://video.test/1"})

    task = asyncio.create_task(play_menu.play_episode(episode))
    await _wait_event(player.started)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert player.events == ["terminate"]
    assert player.finished.is_set()


async def test_player_ignoring_terminate_is_killed_after_grace_delay():
    player = HangingPlayer(ignore_terminate=True)
    task = asyncio.create_task(
        internal_player.wait_for_player(player, terminate_timeout=0.3)
    )
    await _wait_event(player.started)
    task.cancel()
    await _wait_event(player.terminated)
    # A second Ctrl+C during cleanup must not abandon the player:
    # cancellation still only propagates once the player is dead.
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert player.events == ["terminate", "kill"]
    assert player.finished.is_set()


async def test_wait_for_player_returns_exit_code_when_not_cancelled():
    player = HangingPlayer()
    player.returncode = 0
    player.finished.set()

    assert await internal_player.wait_for_player(player) == 0
    assert player.events == []


# Unbounded local config/cache reads.

LIMIT = 1024 * 1024


def _write_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: bytes) -> Path:
    system_dir = tmp_path / "system-config"
    system_dir.mkdir()
    system_file = system_dir / "config.toml"
    system_file.write_bytes(data)
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )
    return system_file


def _config_bytes(total: int) -> bytes:
    head = b"config_version = 1\ndownload = false\n# "
    return head + b"x" * (total - len(head) - 1) + b"\n"


def test_oversize_config_is_backed_up_and_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    original = _config_bytes(LIMIT + 1)
    system_file = _write_config(tmp_path, monkeypatch, original)

    with caplog.at_level(logging.WARNING, logger=config_module.logger.name):
        values = config_module._load_user_config()

    assert values["download"] is True
    backups = [p for p in system_file.parent.iterdir() if ".bak" in p.name]
    assert len(backups) == 1
    assert backups[0].read_bytes() == original
    data = tomllib.loads(system_file.read_text(encoding="utf-8"))
    assert data["config_version"] == config_module.CONFIG_VERSION
    assert data["download"] is True
    assert "unreadable" in caplog.text


@pytest.mark.parametrize("total", [None, LIMIT])
def test_normal_and_exact_limit_config_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, total: int | None
) -> None:
    original = (
        b"config_version = 1\ndownload = false\n"
        if total is None
        else _config_bytes(total)
    )
    system_file = _write_config(tmp_path, monkeypatch, original)

    values = config_module._load_user_config()

    assert values["download"] is False
    assert system_file.read_bytes() == original
    assert [p.name for p in system_file.parent.iterdir()] == ["config.toml"]


def _cache_bytes(total: int) -> bytes:
    payload = json.dumps({"url": "https://anime-sama.pw/"}).encode()
    return payload + b" " * (total - len(payload))


def test_oversize_cache_is_ignored(tmp_path: Path) -> None:
    cache = tmp_path / "last_site_url.json"
    cache.write_bytes(_cache_bytes(LIMIT + 1))
    assert _read_cached_site_url(cache) is None


@pytest.mark.parametrize("total", [None, LIMIT])
def test_normal_and_exact_limit_cache_are_read(
    tmp_path: Path, total: int | None
) -> None:
    cache = tmp_path / "last_site_url.json"
    cache.write_bytes(
        json.dumps({"url": "https://anime-sama.pw/"}).encode()
        if total is None
        else _cache_bytes(total)
    )
    assert _read_cached_site_url(cache) == "https://anime-sama.pw/"


# Local writes must not follow symlinks.


def _plant_symlink(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlink creation is not permitted here")


def test_config_write_does_not_follow_planted_tmp_symlink(
    tmp_path: Path,
) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"victim")
    config_file = tmp_path / "config.toml"
    planted = tmp_path / "config.toml.tmp"
    _plant_symlink(planted, victim)

    config_module._write_user_config(config_file, config_module._default_user_values())

    assert victim.read_bytes() == b"victim"
    assert planted.is_symlink()
    data = tomllib.loads(config_file.read_text(encoding="utf-8"))
    assert data["config_version"] == config_module.CONFIG_VERSION
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "config.toml",
        "config.toml.tmp",
        "victim.txt",
    ]


def test_site_url_cache_write_does_not_follow_symlink(
    tmp_path: Path,
) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"victim")
    cache = tmp_path / "last_site_url.json"
    _plant_symlink(cache, victim)

    top_level._write_site_url_cache(cache, "https://anime-sama.pw")

    assert victim.read_bytes() == b"victim"
    assert not cache.is_symlink()
    payload = json.loads(cache.read_text(encoding="utf-8"))
    assert payload["url"] == "https://anime-sama.pw"
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "last_site_url.json",
        "victim.txt",
    ]


def test_local_writes_use_exclusive_unique_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # O_EXCL proof that does not depend on symlink permission: every
    # write must open a uniquely named tmp with "xb" (O_CREAT|O_EXCL),
    # never the fixed tmp name nor the destination itself, and a
    # pre-existing fixed-name tmp file must be left untouched.
    fixed_tmp = tmp_path / "config.toml.tmp"
    fixed_tmp.write_bytes(b"keep")
    opened: list[tuple[str, str]] = []
    real_open = Path.open

    def recording_open(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        opened.append((self.name, mode))
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", recording_open)
    config_file = tmp_path / "config.toml"
    config_module._write_user_config(config_file, config_module._default_user_values())
    cache = tmp_path / "last_site_url.json"
    top_level._write_site_url_cache(cache, "https://anime-sama.pw")

    assert len(opened) == 2
    assert all(mode == "xb" for _, mode in opened)
    names = [name for name, _ in opened]
    assert len(set(names)) == 2
    assert not set(names) & {
        "config.toml",
        "config.toml.tmp",
        "last_site_url.json",
    }
    assert fixed_tmp.read_bytes() == b"keep"
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "config.toml",
        "config.toml.tmp",
        "last_site_url.json",
    ]


def test_deeply_nested_toml_is_backed_up_and_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    system_dir = tmp_path / "system-config"
    system_dir.mkdir()
    system_file = system_dir / "config.toml"
    depth = 5000
    original = (
        "prefer_languages = " + "[" * depth + '"VOSTFR"' + "]" * depth + "\n"
    ).encode("utf-8")
    system_file.write_bytes(original)
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )

    with caplog.at_level(logging.WARNING, logger=config_module.logger.name):
        config = config_module.load_config()

    assert config.download is True
    backups = [p for p in system_dir.iterdir() if ".bak-" in p.name]
    assert len(backups) == 1
    assert backups[0].read_bytes() == original
    data = tomllib.loads(system_file.read_text(encoding="utf-8"))
    assert data["prefer_languages"] == ["VOSTFR"]
    assert "unreadable" in caplog.text
