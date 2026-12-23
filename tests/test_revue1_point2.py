"""Revue 1 point 2: URLs in errors/logs must never leak secrets.

``_safe_url`` stripped the query/fragment but kept userinfo, and a
malformed IPv6 ``Location`` made it raise ``ValueError`` while building
the error. The episode/downloader/internal-player logs printed whole
player URLs (query token included).
"""

import logging
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from yt_dlp.utils import DownloadError

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api import site_http
from anime_sama_api.cli import config as config_module
from anime_sama_api.cli import internal_player
from anime_sama_api.cli.downloader import download
from anime_sama_api.episode import Episode, Languages, Players
from tests.helpers import make_config

SECRET_URL = "https://user:s3cret@player.example:8443/video?token=abc123#frag"
SAFE_URL = "https://player.example:8443/video"


def test_safe_url_strips_userinfo_query_and_fragment():
    assert site_http._safe_url(SECRET_URL) == SAFE_URL


def test_safe_url_keeps_valid_ipv6_host_and_port():
    url = "https://user:s3cret@[2001:db8::1]:8443/video?token=abc123#frag"
    assert site_http._safe_url(url) == "https://[2001:db8::1]:8443/video"


def test_safe_url_tolerates_malformed_ipv6_and_bad_port():
    assert site_http._safe_url("https://[::1/video?token=abc123") == "<invalid URL>"
    assert site_http._safe_url("https://player.example:99999/video") == "<invalid URL>"


def test_error_for_response_redacts_userinfo_and_survives_bad_ipv6_location():
    request = httpx.Request("GET", "https://example.test/catalogue/?j=abc123")
    redirect = site_http.error_for_response(
        httpx.Response(302, headers={"Location": SECRET_URL}, request=request)
    )
    broken = site_http.error_for_response(
        httpx.Response(
            302,
            headers={"Location": "https://[::1/catalogue?j=abc123"},
            request=request,
        )
    )

    assert SAFE_URL in str(redirect)
    for message in (str(redirect), str(broken)):
        assert "s3cret" not in message
        assert "abc123" not in message
        assert "user:" not in message


def test_episode_dropping_invalid_player_url_logs_redacted(caplog):
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.episode"):
        players = Players([SECRET_URL])

    assert players == []
    assert SAFE_URL in caplog.text
    assert "s3cret" not in caplog.text
    assert "abc123" not in caplog.text


def test_downloader_skipping_invalid_player_url_logs_redacted(caplog, tmp_path):
    episode = SimpleNamespace(
        name="Episode 1",
        series_name="Fake Series",
        season_name="Saison 1",
        languages={"VOSTFR": [SECRET_URL]},
        consume_player=lambda *args: iter([SECRET_URL]),
    )

    with caplog.at_level(logging.WARNING, logger="anime_sama_api.cli.downloader"):
        assert download(cast(Any, episode), tmp_path) is False

    assert SAFE_URL in caplog.text
    assert "s3cret" not in caplog.text
    assert "abc123" not in caplog.text


def _episode_with_token_url() -> Episode:
    return Episode(
        Languages(vostfr=Players(["https://player.example/video?token=abc123"])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )


class _ErrorCodeYoutubeDL:
    def __init__(self, params):
        self.params = params

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def download(self, urls):
        return 1


class _UnhandledErrorYoutubeDL(_ErrorCodeYoutubeDL):
    def download(self, urls):
        raise DownloadError("totally unknown failure")


@pytest.mark.parametrize(
    "fake_youtube_dl", [_ErrorCodeYoutubeDL, _UnhandledErrorYoutubeDL]
)
def test_downloader_fatal_logs_redacted_url(
    monkeypatch, caplog, tmp_path, fake_youtube_dl
):
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake_youtube_dl)

    with caplog.at_level(logging.WARNING, logger="anime_sama_api.cli.downloader"):
        assert download(_episode_with_token_url(), tmp_path) is False

    assert "https://player.example/video" in caplog.text
    assert "abc123" not in caplog.text


def test_internal_player_refusal_redacts_url(monkeypatch):
    monkeypatch.setattr(
        config_module, "config", make_config(["fake-player"]), raising=False
    )

    with pytest.raises(internal_player.PlayerLaunchError) as excinfo:
        internal_player.play_url(SECRET_URL)

    message = str(excinfo.value)
    assert SAFE_URL in message
    assert "s3cret" not in message
    assert "abc123" not in message
