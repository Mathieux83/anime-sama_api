import asyncio
import threading

import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.cli.downloader import LazyEpisode, download, multi_download
from anime_sama_api.episode import Episode, Languages, Players, resolve_reference
from tests.helpers import FAKE_PAYLOAD, make_fake_youtube_dl

PLAYER_URL = "https://player.example/video-1"


def make_episode(name="Episode 1", url=PLAYER_URL):
    return Episode(
        Languages(vostfr=Players([url])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name=name,
    )


def test_download_writes_expected_file_and_returns_true(monkeypatch, tmp_path):
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    result = download(make_episode(), tmp_path)

    assert result is True
    produced = tmp_path / "Episode 1.mp4"
    assert produced.read_bytes() == FAKE_PAYLOAD
    assert len(fake.instances) == 1
    outtmpl = fake.instances[0].params["outtmpl"]
    assert str(tmp_path) in outtmpl
    assert "Episode 1" in outtmpl
    assert fake.instances[0].urls == [PLAYER_URL]


def test_download_returns_false_and_writes_nothing_on_download_error(
    monkeypatch, tmp_path
):
    fake = make_fake_youtube_dl(failing_urls={PLAYER_URL})
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    result = download(make_episode(), tmp_path)

    assert result is False
    assert list(tmp_path.iterdir()) == []
    assert len(fake.instances) == 1
    assert fake.instances[0].urls == [PLAYER_URL]


def test_multi_download_reports_result_per_episode(monkeypatch, tmp_path):
    failing_url = "https://player.example/video-2"
    fake = make_fake_youtube_dl(failing_urls={failing_url})
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episodes = [
        make_episode("Episode 1", PLAYER_URL),
        make_episode("Episode 2", failing_url),
        Episode(Languages(), _name="Episode 3"),
    ]

    results = multi_download(episodes, tmp_path)

    assert results == [True, False, False]
    assert (tmp_path / "Episode 1.mp4").read_bytes() == FAKE_PAYLOAD
    assert not (tmp_path / "Episode 2.mp4").exists()
    assert not (tmp_path / "Episode 3.mp4").exists()
    attempted_urls = [url for instance in fake.instances for url in instance.urls]
    assert attempted_urls == [PLAYER_URL, failing_url]


def test_lazy_episode_consume_player_accepts_prefer_players_keyword():
    # LazyEpisode must stay signature-compatible with
    # Episode.consume_player, keyword argument included.
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        lazy = LazyEpisode(make_episode(), loop, resolve_reference, threading.Event())
        urls = list(
            lazy.consume_player(
                ["VOSTFR"], prefer_players=["player.example"], ban_players=[]
            )
        )
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()

    assert urls == [PLAYER_URL]


@pytest.mark.live
def test_download_live(tmp_path):
    episode = Episode(
        Languages(
            vf=Players(),
            vostfr=Players(["https://s22.anime-sama.to/s2/"]),
        ),
        _name="Episode 1",
    )

    result = download(episode, tmp_path, prefer_languages=["VF", "VOSTFR"])

    assert result is True
    produced = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert produced, "live download produced no file"
    assert all(path.stat().st_size > 0 for path in produced)
