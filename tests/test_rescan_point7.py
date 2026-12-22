"""Rescan point 7: the episode_path template must stay in download_path.

The substituted names were already sanitized, but the template itself
was only checked for unknown placeholders: ``{series}/../../{episode}``
(or an absolute template) made yt-dlp write outside ``download_path``.
Config loading now rejects ``..`` segments and absolute templates with
a clear error, and the downloader re-checks the final resolved path as
a second line of defence for callers bypassing the config.
"""

import json
from pathlib import Path

import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.cli import config as config_module
from anime_sama_api.cli.downloader import download, multi_download
from anime_sama_api.episode import Episode, Languages, Players
from tests.helpers import FAKE_PAYLOAD, make_fake_youtube_dl

PLAYER_URL = "https://player.example/video-1"


def write_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, episode_path: str
) -> None:
    system_dir = tmp_path / "system-config"
    system_dir.mkdir(parents=True, exist_ok=True)
    (system_dir / "config.toml").write_bytes(
        f"episode_path = {json.dumps(episode_path)}\n".encode()
    )
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )
    work_dir = tmp_path / "work"
    work_dir.mkdir(exist_ok=True)
    monkeypatch.chdir(work_dir)


def make_episode() -> Episode:
    return Episode(
        Languages(vostfr=Players([PLAYER_URL])),
        series_name="Series",
        season_name="Saison 1",
        _name="Episode 1",
    )


@pytest.mark.parametrize(
    "episode_path",
    [
        pytest.param("{series}/../../{episode}", id="dotdot-after-series"),
        pytest.param("../{episode}", id="dotdot-leading"),
        pytest.param("{series}\\..\\..\\{episode}", id="dotdot-backslash"),
        pytest.param("/evil/{episode}", id="absolute-posix"),
        pytest.param("\\evil\\{episode}", id="absolute-rooted-backslash"),
        pytest.param("C:/evil/{episode}", id="absolute-drive-slash"),
        pytest.param("C:\\evil\\{episode}", id="absolute-drive-backslash"),
        pytest.param("C:evil/{episode}", id="drive-relative"),
        pytest.param("//server/share/{episode}", id="unc-slash"),
        pytest.param("\\\\server\\share\\{episode}", id="unc-backslash"),
        pytest.param("~/evil/{episode}", id="home"),
        pytest.param("~user/evil/{episode}", id="home-user"),
        pytest.param("", id="empty"),
        pytest.param(".", id="dot-only"),
    ],
)
def test_config_rejects_episode_path_escaping_download_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, episode_path: str
):
    write_config(tmp_path, monkeypatch, episode_path)

    with pytest.raises(
        config_module.ConfigError, match=r"episode_path.*relative.*download_path"
    ):
        config_module.load_config()


@pytest.mark.parametrize(
    "episode_path",
    [
        "{series}/{season}/{episode}",
        "{episode}",
        "S{season}/{episode}{release_year_parentheses}",
        "foo..bar/{episode}",
        "./{series}/{episode}",
    ],
)
def test_config_keeps_normal_episode_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, episode_path: str
):
    write_config(tmp_path, monkeypatch, episode_path)

    config = config_module.load_config()

    assert config.episode_path == episode_path


@pytest.mark.parametrize(
    "episode_path",
    [
        pytest.param("{series}/../../{episode}", id="dotdot-after-series"),
        pytest.param("../../{episode}", id="dotdot-leading"),
        pytest.param("", id="empty"),
    ],
)
def test_download_refuses_template_escaping_download_path(
    monkeypatch, tmp_path: Path, episode_path: str
):
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    with pytest.raises(ValueError, match=r"episode_path.*download_path"):
        download(make_episode(), tmp_path, episode_path=episode_path)

    assert fake.instances == []


def test_download_refuses_absolute_template(monkeypatch, tmp_path: Path):
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    outside = tmp_path.parent / "outside-point7"
    episode_path = (outside / "{episode}").as_posix()

    with pytest.raises(ValueError, match=r"episode_path.*download_path"):
        download(make_episode(), tmp_path, episode_path=episode_path)

    assert fake.instances == []
    assert not outside.exists()


def test_multi_download_refuses_template_escaping_download_path(
    monkeypatch, tmp_path: Path
):
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    with pytest.raises(ValueError, match=r"episode_path.*download_path"):
        multi_download(
            [make_episode()],
            tmp_path,
            episode_path="{series}/../../{episode}",
        )

    assert fake.instances == []


def test_download_normal_template_unchanged(monkeypatch, tmp_path: Path):
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    result = download(
        make_episode(), tmp_path, episode_path="{series}/{season}/{episode}"
    )

    assert result is True
    expected = tmp_path / "Series" / "Saison 1" / "Episode 1"
    assert fake.instances[0].params["outtmpl"] == f"{expected}.%(ext)s"
    assert expected.with_suffix(".mp4").read_bytes() == FAKE_PAYLOAD
