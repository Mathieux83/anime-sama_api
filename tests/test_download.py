import asyncio
import threading

import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.cli.downloader import LazyEpisode, download, multi_download
from anime_sama_api.episode import Episode, Languages, Players, resolve_reference
from anime_sama_api.top_level import AnimeSama
from tests.helpers import FAKE_PAYLOAD, make_fake_youtube_dl, run_sync

PLAYER_URL = "https://player.example/video-1"


def make_episode(name="Episode 1", url=PLAYER_URL, index=1):
    return Episode(
        Languages(vostfr=Players([url])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name=name,
        index=index,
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


def test_multi_download_disambiguates_episodes_with_same_name(monkeypatch, tmp_path):
    # Two episodes sharing a name must not share one output file:
    # with overwrites disabled, the second would be skipped yet
    # counted as a success. Duplicates get their episode index
    # appended; non-duplicate names stay unchanged (covered by
    # test_multi_download_reports_result_per_episode above).
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episodes = [
        make_episode("Episode 1", PLAYER_URL, index=1),
        make_episode("Episode 1", "https://player.example/video-2", index=2),
    ]

    results = multi_download(episodes, tmp_path, concurrent_downloads={"video": 2})

    assert results == [True, True]
    assert (tmp_path / "Episode 1 (1).mp4").read_bytes() == FAKE_PAYLOAD
    assert (tmp_path / "Episode 1 (2).mp4").read_bytes() == FAKE_PAYLOAD
    assert not (tmp_path / "Episode 1.mp4").exists()
    outtmpls = {instance.params["outtmpl"] for instance in fake.instances}
    assert len(outtmpls) == 2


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
def test_download_live(tmp_path, live_site_url):
    # Build the episode from the real catalogue on the resolved site:
    # a hard-coded player URL rots at the next domain migration.
    # Gumball episodes are short, and video_format="worst" bounds the
    # download weight to a single small file.
    #
    # Seasons are tried in order, first episode of each, stopping at
    # the first successful download: some player hosts serve HLS
    # tokens bound to the client IP, which legitimately fail behind
    # rotating-egress proxies, and yt-dlp does not support every host.
    # Walking the seasons keeps this test about download() working
    # end to end on the live site, not about one host's token policy.
    # If no season downloads, the test fails explicitly.
    async def gumball_first_episodes() -> list[Episode]:
        anime_sama = AnimeSama(site_url=live_site_url)
        results = await anime_sama.search("gumball")
        catalogue = next(
            (
                result
                for result in results
                if result.url.endswith("/catalogue/le-monde-incroyable-de-gumball/")
            ),
            None,
        )
        assert catalogue is not None, "Gumball catalogue not found in live search"
        seasons = await catalogue.seasons()
        assert seasons, "Gumball catalogue exposes no season on the live site"
        first_episodes = []
        for season in seasons:
            episodes = await season.episodes()
            assert episodes, (
                f"Gumball {season.name} exposes no episode on the live site"
            )
            first_episodes.append(episodes[0])
        return first_episodes

    attempted: list[str] = []
    for index, episode in enumerate(run_sync(gumball_first_episodes())):
        target = tmp_path / f"season-{index + 1}"
        target.mkdir()
        downloaded = download(
            episode,
            target,
            video_format="worst",
            prefer_languages=["VF", "VOSTFR"],
        )
        if downloaded:
            produced = [path for path in target.rglob("*") if path.is_file()]
            assert produced, "live download produced no file"
            assert all(path.stat().st_size > 0 for path in produced)
            return
        attempted.append(episode.season_name)

    raise AssertionError(
        "live download failed for the first episode of every Gumball "
        f"season tried: {attempted}"
    )
