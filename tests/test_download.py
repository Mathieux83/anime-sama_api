import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, cast

import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.cli.downloader import (
    LazyEpisode,
    download,
    download_episodes,
    multi_download,
    sanitize_path_segment,
)
from anime_sama_api.episode import (
    DeferredPlayers,
    Episode,
    Languages,
    Players,
    iter_resolved_players,
    resolve_reference,
)
from anime_sama_api.link_resolver import LinkError, LinkResolver
from anime_sama_api.top_level import AnimeSama
from tests.helpers import FAKE_PAYLOAD, FakeResolver, make_fake_youtube_dl, run_sync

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


def test_download_escapes_percent_signs_in_outtmpl(monkeypatch, tmp_path):
    # yt-dlp expands %(field)s in outtmpl: a literal % in the target
    # path or episode name (e.g. "50%(id)s") must be doubled to %% so
    # it is not replaced by the video id; only the trailing %(ext)s
    # stays a template.
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    result = download(make_episode("50%(id)s"), tmp_path / "100%")

    assert result is True
    outtmpl = fake.instances[0].params["outtmpl"]
    assert outtmpl == str(tmp_path / "100%%" / "50%%(id)s") + ".%(ext)s"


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


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("CON .txt", "_CON .txt"),
        ("COM1 .txt", "_COM1 .txt"),
        ("CONIN$", "_CONIN$"),
        ("conout$.txt", "_conout$.txt"),
        ("CONIN$ .txt", "_CONIN$ .txt"),
        ("CONSOLE .txt", "CONSOLE .txt"),
        ("foo .txt", "foo .txt"),
    ],
)
def test_sanitized_segment_reserved_space_or_dollar(raw, expected):
    assert sanitize_path_segment(raw) == expected


def test_sanitized_segment_caps_long_name_200_bytes_stable_hash():
    long_name = "\u00e9" * 150  # 300 UTF-8 bytes
    cleaned = sanitize_path_segment(long_name)
    assert len(cleaned.encode()) <= 200
    assert cleaned == sanitize_path_segment(long_name)
    assert cleaned.startswith("\u00e9" * 50)
    other = sanitize_path_segment("\u00e9" * 149 + "\u00e8")
    assert other != cleaned
    assert len(other.encode()) <= 200


def test_sanitized_segment_cap_preserves_short_extension():
    cleaned = sanitize_path_segment("a" * 300 + ".txt")
    assert len(cleaned.encode()) <= 200
    assert cleaned.endswith(".txt")


def make_skipping_youtube_dl():
    """Fake yt-dlp honouring overwrites=False: an existing target
    is skipped and the run still returns exit code 0."""

    class SkippingYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params):
            self.params = params
            self.urls = []
            SkippingYoutubeDL.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def download(self, urls):
            self.urls = list(urls)
            target = Path(self.params["outtmpl"].replace("%(ext)s", "mp4"))
            if target.exists():
                return 0
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(FAKE_PAYLOAD)
            return 0

    return SkippingYoutubeDL


def test_download_redownloads_over_empty_existing_file(monkeypatch, tmp_path):
    # Zero-byte leftover: overwrites=False would skip it and still
    # report success, leaving the corrupt empty file in place.
    (tmp_path / "Episode 1.mp4").write_bytes(b"")
    fake = make_skipping_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    result = download(make_episode(), tmp_path)
    assert result is True
    assert (tmp_path / "Episode 1.mp4").read_bytes() == FAKE_PAYLOAD


def test_download_existing_exact_file_alone_is_not_success(monkeypatch, tmp_path):
    # Success requires an output produced or modified by this run:
    # an untouched pre-existing file, even at the exact output path,
    # is not proof that this attempt downloaded anything.
    (tmp_path / "Episode 1.mp4").write_bytes(b"already-there")
    fake = make_skipping_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    result = download(make_episode(), tmp_path)
    assert result is False
    assert (tmp_path / "Episode 1.mp4").read_bytes() == b"already-there"


def test_download_empty_output_is_not_success(monkeypatch, tmp_path):
    fake = make_fake_youtube_dl(payload=b"")
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    result = download(make_episode(), tmp_path)
    assert result is False


def make_writing_youtube_dl(filename=None, payload=FAKE_PAYLOAD):
    """Fake yt-dlp writing one named file (or nothing), exit code 0."""

    class WritingYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params):
            self.params = params
            self.urls = []
            WritingYoutubeDL.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def download(self, urls):
            self.urls = list(urls)
            if filename is not None:
                target = Path(self.params["outtmpl"]).parent / filename
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(payload)
            return 0

    return WritingYoutubeDL


@pytest.mark.parametrize("sidecar", ["Episode 1.srt", "Episode 1.txt"])
def test_download_sidecar_does_not_mask_empty_output(monkeypatch, tmp_path, sidecar):
    # A non-empty subtitle/note next to an empty video is not a
    # successful download.
    (tmp_path / sidecar).write_bytes(b"sidecar")
    fake = make_fake_youtube_dl(payload=b"")
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    result = download(make_episode(), tmp_path)
    assert result is False
    assert (tmp_path / sidecar).read_bytes() == b"sidecar"
    assert (tmp_path / "Episode 1.mp4").read_bytes() == b""


def test_download_no_output_is_not_success(monkeypatch, tmp_path):
    # Exit code 0 with no file at all is a failure, not a success.
    fake = make_writing_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    result = download(make_episode(), tmp_path)
    assert result is False
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("sidecar", ["Episode 1.srt", "Episode 1.txt"])
def test_download_existing_sidecar_alone_is_not_success(monkeypatch, tmp_path, sidecar):
    (tmp_path / sidecar).write_bytes(b"sidecar")
    fake = make_writing_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    result = download(make_episode(), tmp_path)
    assert result is False
    assert (tmp_path / sidecar).read_bytes() == b"sidecar"


@pytest.mark.parametrize(
    "sidecar",
    ["Episode 1.srt", "Episode 1.txt", "Episode 1.info.json", "Episode 1.jpg"],
)
def test_download_new_sidecar_alone_is_not_success(monkeypatch, tmp_path, sidecar):
    # Writing only a subtitle/description/thumbnail sidecar during
    # the attempt does not make the download a success.
    fake = make_writing_youtube_dl(sidecar)
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    result = download(make_episode(), tmp_path)
    assert result is False


@pytest.mark.parametrize("payload", [b"", b"sample"])
def test_download_media_neighbour_is_never_deleted_or_success(
    monkeypatch, tmp_path, payload
):
    # Episode 1.sample.mkv shares the output prefix but is not the
    # exact <stem>.<ext> output: never deleted when empty, never a
    # success when non-empty and yt-dlp writes nothing.
    neighbour = tmp_path / "Episode 1.sample.mkv"
    neighbour.write_bytes(payload)
    fake = make_writing_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    result = download(make_episode(), tmp_path)
    assert result is False
    assert neighbour.read_bytes() == payload


def test_download_new_media_neighbour_alone_is_not_success(monkeypatch, tmp_path):
    # Even a file written during the attempt only counts at the exact
    # output name; an infix neighbour is not the episode output.
    fake = make_writing_youtube_dl("Episode 1.sample.mkv")
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    result = download(make_episode(), tmp_path)
    assert result is False
    assert (tmp_path / "Episode 1.sample.mkv").read_bytes() == FAKE_PAYLOAD


def test_download_modified_exact_output_is_success(monkeypatch, tmp_path):
    (tmp_path / "Episode 1.mp4").write_bytes(b"old")
    fake = make_writing_youtube_dl("Episode 1.mp4")
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    result = download(make_episode(), tmp_path)
    assert result is True
    assert (tmp_path / "Episode 1.mp4").read_bytes() == FAKE_PAYLOAD


def test_download_keeps_empty_neighbour_files(monkeypatch, tmp_path):
    # Only a known empty video output may be dropped before a try:
    # empty notes, subtitles and unknown neighbours are user files.
    neighbours = [
        "Episode 1.txt",
        "Episode 1.srt",
        "Episode 1.xyz",
        "Episode 1.sample.mkv",
    ]
    for name in neighbours:
        (tmp_path / name).write_bytes(b"")
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    result = download(make_episode(), tmp_path)
    assert result is True
    for name in neighbours:
        assert (tmp_path / name).read_bytes() == b""
    assert (tmp_path / "Episode 1.mp4").read_bytes() == FAKE_PAYLOAD


def test_download_new_unknown_extension_output_is_not_success(monkeypatch, tmp_path):
    # Success requires a media allowlist extension (tour 4 vague 2
    # point 7): a new non-empty file with an unknown extension is
    # not a download output, even though the attempt wrote it.
    fake = make_writing_youtube_dl("Episode 1.xyz")
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    result = download(make_episode(), tmp_path)
    assert result is False
    assert (tmp_path / "Episode 1.xyz").read_bytes() == FAKE_PAYLOAD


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
    # counted as a success. Duplicates get their position in the
    # batch appended; non-duplicate names stay unchanged (covered by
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


def test_multi_download_disambiguates_same_name_and_same_index(monkeypatch, tmp_path):
    # S1E1 and S2E1 can share the name AND the episode index (the
    # index restarts every season): suffixing the index would still
    # collide, so the suffix is the position in the batch.
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episodes = [
        make_episode("Episode 1", PLAYER_URL, index=1),
        make_episode("Episode 1", "https://player.example/video-2", index=1),
    ]

    results = multi_download(episodes, tmp_path, concurrent_downloads={"video": 2})

    assert results == [True, True]
    assert (tmp_path / "Episode 1 (1).mp4").read_bytes() == FAKE_PAYLOAD
    assert (tmp_path / "Episode 1 (2).mp4").read_bytes() == FAKE_PAYLOAD
    assert not (tmp_path / "Episode 1.mp4").exists()
    outtmpls = {instance.params["outtmpl"] for instance in fake.instances}
    assert len(outtmpls) == 2


def test_multi_download_reserves_final_paths_against_suffixed_singleton(
    monkeypatch, tmp_path
):
    # Audit batch A, A, "A (1)": suffixing the duplicates by position
    # used to give the first duplicate "A (1)", the very path of the
    # third episode, so two downloads shared one file. Final paths
    # are reserved in a set: the singleton keeps its name and the
    # duplicates take the first suffixes still free.
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episodes = [
        make_episode("Episode 1", PLAYER_URL, index=1),
        make_episode("Episode 1", "https://player.example/video-2", index=2),
        make_episode("Episode 1 (1)", "https://player.example/video-3", index=3),
    ]

    results = multi_download(episodes, tmp_path, concurrent_downloads={"video": 3})

    assert results == [True, True, True]
    produced = {path.name for path in tmp_path.iterdir()}
    assert produced == {
        "Episode 1 (1).mp4",
        "Episode 1 (2).mp4",
        "Episode 1 (3).mp4",
    }
    outtmpls = {instance.params["outtmpl"] for instance in fake.instances}
    assert len(outtmpls) == 3


def test_multi_download_without_duplicates_keeps_names_unchanged(monkeypatch, tmp_path):
    # No duplicate base path: nothing is suffixed, not even a name
    # that already looks suffixed.
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episodes = [
        make_episode("Episode 1", PLAYER_URL, index=1),
        make_episode("Episode 1 (1)", "https://player.example/video-2", index=2),
        make_episode("Episode 2", "https://player.example/video-3", index=3),
    ]

    results = multi_download(episodes, tmp_path, concurrent_downloads={"video": 3})

    assert results == [True, True, True]
    produced = {path.name for path in tmp_path.iterdir()}
    assert produced == {"Episode 1.mp4", "Episode 1 (1).mp4", "Episode 2.mp4"}


def test_multi_download_large_batch_final_paths_are_unique(monkeypatch, tmp_path):
    # 50 duplicates of "Episode 1" plus the 50 singletons
    # "Episode 1 (1)" .. "Episode 1 (50)" whose names occupy every
    # suffix the duplicates would naturally take: all 100 final
    # paths must still be distinct.
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episodes = [
        make_episode("Episode 1", f"https://player.example/dup-{i}", index=i)
        for i in range(1, 51)
    ] + [
        make_episode(f"Episode 1 ({i})", f"https://player.example/single-{i}", index=i)
        for i in range(1, 51)
    ]

    results = multi_download(episodes, tmp_path, concurrent_downloads={"video": 8})

    assert results == [True] * 100
    produced = {path.name for path in tmp_path.iterdir()}
    assert len(produced) == 100
    outtmpls = {instance.params["outtmpl"] for instance in fake.instances}
    assert len(outtmpls) == 100


def consume_lazy(episode, prefer_players, ban_players):
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        lazy = LazyEpisode(episode, loop, resolve_reference, threading.Event())
        return list(
            lazy.consume_player(
                ["VOSTFR"], prefer_players=prefer_players, ban_players=ban_players
            )
        )
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()


def test_lazy_episode_consume_player_accepts_prefer_players_keyword():
    # LazyEpisode must stay signature-compatible with
    # Episode.consume_player, keyword argument included.
    urls = consume_lazy(make_episode(), ["player.example"], [])

    assert urls == [PLAYER_URL]


def test_lazy_episode_prefers_host_first_and_keeps_bans_and_stable_order():
    # Players swaps its first two URLs, so candidates arrive a, b, c, d.
    episode = Episode(
        Languages(
            vostfr=Players(
                [
                    "https://b.com/2",
                    "https://a.com/1",
                    "https://c.com/3",
                    "https://d.com/4",
                ]
            )
        ),
        _name="Episode 1",
    )

    urls = consume_lazy(episode, ["b.com"], ["c.com"])

    assert urls == ["https://b.com/2", "https://a.com/1", "https://d.com/4"]


def test_lazy_episode_language_beats_preferred_host_and_failure_falls_back():
    resolver = cast(
        LinkResolver,
        FakeResolver(
            {
                "lien:1": "https://a.com/1",
                "lien:2": LinkError("absent"),
                "lien:3": "https://b.com/3",
            }
        ),
    )
    episode = Episode(
        Languages(
            {
                "vostfr": DeferredPlayers(["lien:1", "lien:2"], resolver),
                "vf": DeferredPlayers(["lien:3"], resolver),
            }
        ),
        _name="Episode 1",
    )

    # The preferred b.com only exists in VF (or fails in VOSTFR):
    # VOSTFR still wins, then VF follows as fallback.
    assert consume_lazy(episode, ["b.com"], []) == [
        "https://a.com/1",
        "https://b.com/3",
    ]


async def test_preferred_host_resolves_whole_language_before_first_url():
    fake = FakeResolver(
        {
            "lien:1": "https://a.com/1",
            "lien:2": "https://b.com/2",
            "lien:3": "https://b.com/3",
        }
    )
    resolver = cast(LinkResolver, fake)
    episode = Episode(
        Languages(
            {
                "vostfr": DeferredPlayers(["lien:1", "lien:2"], resolver),
                "vf": DeferredPlayers(["lien:3"], resolver),
            }
        ),
        _name="Episode 1",
    )

    stream = iter_resolved_players(episode, ["VOSTFR"], prefer_players=["b.com"])
    assert await anext(stream) == "https://b.com/2"
    # Both VOSTFR references resolved before choosing; VF untouched.
    assert fake.calls == ["lien:1", "lien:2"]
    await stream.aclose()


def make_retryable_youtube_dl():
    """Fake YoutubeDL whose every attempt fails with a retryable error."""

    class RetryableYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params):
            self.params = params
            self.urls = []
            RetryableYoutubeDL.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def download(self, urls):
            self.urls = list(urls)
            raise downloader_module.DownloadError(
                "HTTPError 503: Service Temporarily Unavailable"
            )

    return RetryableYoutubeDL


def test_download_retry_wait_stops_promptly_when_stopped_set(monkeypatch, tmp_path):
    # Ctrl+C path: the backoff between retries can reach ~512 s, so the
    # wait must wake up as soon as the stop event is set instead of
    # sleeping through it. The jitter is pinned to a 60 s delay; without
    # an interruptible wait this test would take a minute.
    fake = make_retryable_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    monkeypatch.setattr(downloader_module.random, "uniform", lambda a, b: 60.0)
    stopped = threading.Event()
    timer = threading.Timer(0.2, stopped.set)
    timer.start()
    try:
        started = time.monotonic()
        result = download(make_episode(), tmp_path, stopped=stopped)
        elapsed = time.monotonic() - started
    finally:
        timer.cancel()

    assert result is False
    assert elapsed < 5
    assert len(fake.instances) == 1


def test_download_hook_aborts_when_stopped_set_during_download(monkeypatch, tmp_path):
    # A stop requested mid-download must abort through the progress
    # hook instead of letting yt-dlp run to completion.
    stopped = threading.Event()

    class StoppingYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params):
            self.params = params
            StoppingYoutubeDL.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def download(self, urls):
            stopped.set()
            for hook in self.params.get("progress_hooks", []):
                hook(
                    {
                        "status": "downloading",
                        "downloaded_bytes": 1,
                        "total_bytes": 10,
                    }
                )
            return 0

    monkeypatch.setattr(downloader_module, "YoutubeDL", StoppingYoutubeDL)

    result = download(make_episode(), tmp_path, stopped=stopped)

    assert result is False
    assert len(StoppingYoutubeDL.instances) == 1
    assert list(tmp_path.iterdir()) == []


def test_multi_download_with_stopped_set_attempts_nothing(monkeypatch, tmp_path):
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    stopped = threading.Event()
    stopped.set()
    episodes = [make_episode("Episode 1"), make_episode("Episode 2")]

    results = multi_download(episodes, tmp_path, stopped=stopped)

    assert results == [False, False]
    assert fake.instances == []


def test_download_episodes_cancellation_interrupts_retry_wait(monkeypatch, tmp_path):
    # End to end Ctrl+C: cancelling download_episodes while a worker is
    # parked in the retry backoff must return promptly, not after the
    # (here pinned to 60 s) sleep.
    fake = make_retryable_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    monkeypatch.setattr(downloader_module.random, "uniform", lambda a, b: 60.0)
    config = SimpleNamespace(
        download_path=tmp_path,
        episode_path="{episode}",
        concurrent_downloads={"video": 1, "fragment": 1},
        prefer_languages=["VOSTFR"],
        players_config=SimpleNamespace(prefers=[], bans=[]),
        max_retry_time=1024,
        format="",
        format_sort="",
        show_players=False,
    )

    async def cancel_during_backoff():
        task = asyncio.create_task(download_episodes([make_episode()], config))
        await asyncio.sleep(0.5)
        started = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return time.monotonic() - started

    elapsed = run_sync(cancel_during_backoff())

    assert elapsed < 5
    assert len(fake.instances) == 1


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
