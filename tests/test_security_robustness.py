"""Path sanitization, hash/eq coherence, lazy config (PEP 562)."""

import os
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli.downloader import download, sanitize_path_segment
from anime_sama_api.episode import Episode, Languages, Players
from anime_sama_api.season import Season
from tests.helpers import FAKE_PAYLOAD, make_fake_youtube_dl

REPO_ROOT = Path(__file__).resolve().parent.parent
PLAYER_URL = "https://player.example/video-1"


@pytest.mark.parametrize(
    "raw",
    [
        "../../evil",
        "..\\..\\evil",
        "/etc/passwd",
        "a/b",
        "a\\b",
        "..",
        ".",
        "name\x00with\x1fcontrols",
        "trailing dots...",
        "trailing space ",
    ],
)
def test_sanitized_segment_cannot_escape(raw):
    cleaned = sanitize_path_segment(raw)
    assert "/" not in cleaned
    assert "\\" not in cleaned
    assert ".." not in cleaned
    assert cleaned not in ("", ".", "..")
    assert all(unicodedata.category(char) != "Cc" for char in cleaned)
    assert not cleaned.endswith((".", " "))
    # The cleaned segment stays a single component under any base.
    base = Path("/downloads")
    assert (base / cleaned).parent == base


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("CON", "_CON"),
        ("con", "_con"),
        ("PRN.txt", "_PRN.txt"),
        ("AUX", "_AUX"),
        ("NUL", "_NUL"),
        ("COM1", "_COM1"),
        ("COM9", "_COM9"),
        ("lpt9", "_lpt9"),
        ("LPT1.txt", "_LPT1.txt"),
        # Not reserved device names: COM0/LPT0 do not exist, and
        # longer stems merely starting with a reserved prefix are fine.
        ("COM0", "COM0"),
        ("LPT0", "LPT0"),
        ("COM10", "COM10"),
        ("CONSOLE", "CONSOLE"),
        ("auxiliary", "auxiliary"),
    ],
)
def test_sanitized_segment_neutralizes_windows_reserved_names(raw, expected):
    assert sanitize_path_segment(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a\x80b", "a_b"),
        ("a\x9fb", "a_b"),
        ("a\x85b\x9cc", "a_b_c"),
        ("\x80\x9f", "__"),
        ("Episode\x7f 1", "Episode_ 1"),
    ],
)
def test_sanitized_segment_neutralizes_c1_controls(raw, expected):
    cleaned = sanitize_path_segment(raw)
    assert cleaned == expected
    assert all(unicodedata.category(char) != "Cc" for char in cleaned)


def test_sanitized_segment_keeps_normal_names():
    assert sanitize_path_segment("Episode 1") == "Episode 1"
    assert sanitize_path_segment("Saison 2") == "Saison 2"
    assert sanitize_path_segment("L'Attaque des Titans") == "L'Attaque des Titans"


def test_download_with_hostile_names_stays_inside_target(monkeypatch, tmp_path):
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episode = Episode(
        Languages(vostfr=Players([PLAYER_URL])),
        series_name="../../evil-series",
        season_name="..\\evil-season",
        _name="../../../evil-episode",
    )

    result = download(episode, tmp_path, episode_path="{series}/{season}/{episode}")

    assert result is True
    produced = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert len(produced) == 1
    assert produced[0].is_relative_to(tmp_path)
    assert produced[0].read_bytes() == FAKE_PAYLOAD
    outtmpl = fake.instances[0].params["outtmpl"]
    assert ".." not in outtmpl


def test_catalogue_hash_matches_equality():
    first = Catalogue("https://example.test/catalogue/one/", name="One")
    second = Catalogue(
        "https://example.test/catalogue/one/",
        name="Different name",
        alternative_names=["Alias"],
    )
    other = Catalogue("https://example.test/catalogue/two/", name="One")

    assert first == second
    assert hash(first) == hash(second)
    assert len({first, second, other}) == 2
    assert {first: "found"}[second] == "found"


def test_season_is_hashable_by_url():
    first = Season("https://example.test/saison1/", name="Saison 1")
    second = Season("https://example.test/saison1/", name="Renamed")
    other = Season("https://example.test/saison2/", name="Saison 1")

    assert first == second
    assert hash(first) == hash(second)
    assert len({first, second, other}) == 2
    assert {first: "found"}[second] == "found"


def run_python(tmp_path, code, *, config_text=None):
    xdg = tmp_path / "xdg"
    config_dir = xdg / "anime-sama_api"
    config_dir.mkdir(parents=True)
    if config_text is not None:
        (config_dir / "config.toml").write_text(config_text, encoding="utf-8")
    env = {
        **os.environ,
        "XDG_CONFIG_HOME": str(xdg),
        "PYTHONPATH": str(REPO_ROOT),
        "NO_PROXY": "localhost,127.0.0.1",
        "no_proxy": "localhost,127.0.0.1",
    }
    # platformdirs ignores XDG_CONFIG_HOME on Windows (known folders),
    # so pin user_config_dir directly before the package is imported.
    prefix = (
        "import platformdirs; "
        f"platformdirs.user_config_dir = lambda *a, **k: {str(config_dir)!r}; "
    )
    return subprocess.run(
        [sys.executable, "-c", prefix + code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )


def test_importing_package_with_malformed_config_does_not_raise(tmp_path):
    result = run_python(
        tmp_path,
        "import anime_sama_api; print('import-ok')",
        config_text="this is [not valid toml",
    )
    assert result.returncode == 0, result.stderr
    assert "import-ok" in result.stdout


def test_accessing_malformed_config_recovers_with_backup_and_defaults(tmp_path):
    # Point 11 v2: unreadable config backed up (.bak), clean default
    # file written, warning naming it; defaults then load.
    result = run_python(
        tmp_path,
        "from anime_sama_api.cli.config import config; print(config.episode_path)",
        config_text="this is [not valid toml",
    )
    assert result.returncode == 0, result.stderr
    assert "{episode}" in result.stdout
    assert "config.toml" in result.stderr


def test_lazy_config_loads_defaults_on_first_access(tmp_path):
    result = run_python(
        tmp_path,
        "from anime_sama_api.cli.config import config; "
        "print(config.episode_path); print(config.prefer_languages)",
    )
    assert result.returncode == 0, result.stderr
    assert "{episode}" in result.stdout
