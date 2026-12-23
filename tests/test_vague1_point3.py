"""Vague 1 point 3: direct (non-``lien:``) players must be validated.

``validate_url`` only guarded resolved ``lien:`` references: a direct
``Players`` list could carry ``file:///etc/passwd``, ``javascript:...``
or an option-like ``--fullscreen`` straight into ``consume_player``,
the internal player argv and yt-dlp. Direct URLs are now validated
(http/https, host, no userinfo) at construction, again at direct
consumption (the list stays mutable), at player launch and in the
downloader loop. Players known to support ``--`` (mpv, vlc) get it
before the URL; any other target starting with ``-`` is refused by
the same validation.
"""

from typing import cast

import pytest

from anime_sama_api.cli import config as config_module
from anime_sama_api.cli import downloader as downloader_module
from anime_sama_api.cli import internal_player
from anime_sama_api.cli.internal_player import PlayerLaunchError
from anime_sama_api.episode import Episode, Languages, Players
from tests.helpers import make_config, make_fake_youtube_dl

INVALID = [
    "file:///etc/passwd",
    "javascript:alert(1)",
    "--fullscreen",
    "-x",
    "//evil.test/embed",
    "evil.test/embed",
    "https://user:pass@evil.test/embed",
    "https://[evil.test/embed",
    "",
]


def test_players_construction_drops_non_http_urls():
    players = Players(
        [
            "file:///etc/passwd",
            "https://a.test/1",
            "javascript:alert(1)",
            "--fullscreen",
            "https://b.test/2",
            "http://c.test/3",
        ]
    )
    # Invalid entries dropped; the swap applies to the valid ones.
    assert list(players) == [
        "https://b.test/2",
        "https://a.test/1",
        "http://c.test/3",
    ]


@pytest.mark.parametrize("url", INVALID)
def test_players_construction_drops_each_invalid_url(url):
    assert list(Players([url])) == []


def test_consume_player_revalidates_after_mutation():
    players = Players(["https://a.test/1"])
    # list mutation bypasses construction validation.
    players.insert(0, "--fullscreen")
    players.insert(1, "file:///etc/passwd")
    players.append("javascript:alert(1)")
    episode = Episode(Languages(vostfr=players), _name="Episode 1")

    assert list(episode.consume_player(["VOSTFR"])) == ["https://a.test/1"]
    assert episode.best(["VOSTFR"]) == "https://a.test/1"
    assert players.sort_and_filter([], []) == ["https://a.test/1"]


@pytest.fixture
def launched(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    commands: list[list[str]] = []

    def fake_open(command: list[str]) -> str:
        commands.append(list(command))
        return "process"

    monkeypatch.setattr(internal_player, "open_silent_process", fake_open)
    return commands


def set_player(monkeypatch: pytest.MonkeyPatch, command: list[str]) -> None:
    monkeypatch.setattr(config_module, "config", make_config(command), raising=False)


@pytest.mark.parametrize("url", INVALID)
def test_play_url_refuses_invalid_target(monkeypatch, launched, url):
    set_player(monkeypatch, ["mpv"])

    with pytest.raises(PlayerLaunchError):
        internal_player.play_url(url)
    assert launched == []


def test_play_url_mpv_gets_double_dash_before_url(monkeypatch, launched):
    set_player(monkeypatch, ["mpv", "--profile=anime"])

    internal_player.play_url("https://a.test/1", ["--fullscreen"])

    assert launched == [
        ["mpv", "--profile=anime", "--fullscreen", "--", "https://a.test/1"]
    ]


def test_play_url_vlc_exe_gets_double_dash_before_url(monkeypatch, launched):
    vlc = r"C:\Program Files\VideoLAN\VLC\vlc.exe"
    set_player(monkeypatch, [vlc])

    internal_player.play_url("https://a.test/1")

    assert launched == [[vlc, "--", "https://a.test/1"]]


def test_play_url_unknown_player_gets_no_double_dash(monkeypatch, launched):
    set_player(monkeypatch, ["fake-player"])

    internal_player.play_url("https://a.test/1")

    assert launched == [["fake-player", "https://a.test/1"]]


class _FakeEpisode:
    """Episode double whose consume_player yields raw, unvalidated URLs."""

    def __init__(self, urls: list[str]) -> None:
        self._urls = urls
        self.name = "Episode 1"
        self.series_name = "Fake Series"
        self.season_name = "Saison 1"
        self.languages = {"vostfr": ["https://a.test/1"]}

    def consume_player(self, prefer_languages, prefer_players=None, ban_players=None):
        yield from self._urls


def test_download_skips_invalid_players_before_yt_dlp(monkeypatch, tmp_path):
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episode = _FakeEpisode(["--fullscreen", "file:///etc/passwd", "https://a.test/1"])

    assert downloader_module.download(cast(Episode, episode), tmp_path) is True
    assert [url for instance in fake.instances for url in instance.urls] == [
        "https://a.test/1"
    ]


def test_download_all_invalid_players_never_reaches_yt_dlp(monkeypatch, tmp_path):
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episode = _FakeEpisode(["javascript:alert(1)", "--fullscreen"])

    assert downloader_module.download(cast(Episode, episode), tmp_path) is False
    assert fake.instances == []
