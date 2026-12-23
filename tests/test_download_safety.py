"""Download safety: paths, symlinks, media extensions, output names.

The episode_path template and the final output must stay inside
download_path, a symlinked exact output is never followed, and only a
known media container counts as a successful download (sidecars and
non-media files do not). Output names keep their release-year
parentheses and percent-decoded URL segments. A preflight OSError, a
retry after a partial write, or a rate limit must not lose the rest
of the batch or its partial summary, and trailing-dot host bans still
match.
"""

import io
import json
from pathlib import Path
from typing import Any, ClassVar, Self

import httpx
import pytest
from rich.console import Console

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli import config as config_module
from anime_sama_api.cli import internal_player, play_menu
from anime_sama_api.cli.downloader import download, multi_download
from anime_sama_api.episode import Episode, Languages, Players
from anime_sama_api.link_resolver import LinkError, RateLimitedError
from anime_sama_api.season import Season
from tests.helpers import (
    FAKE_PAYLOAD,
    FakeProcess,
    RecordingConsole,
    make_config,
    make_fake_youtube_dl,
)
from tests.helpers import make_episode as make_episode_rate_limit_summary
from tests.helpers import make_episode as make_episode_trailing_dot_and_media

# --- The episode_path template must stay in download_path. ---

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


# --- A preflight OSError must not lose the batch. ---

PLAYER_URL_PREFLIGHT_OSERROR = "https://player.example/video-1"


def make_episode_preflight_oserror(name: str, index: int) -> Episode:
    return Episode(
        Languages(vostfr=Players([PLAYER_URL_PREFLIGHT_OSERROR])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name=name,
        index=index,
    )


def make_batch() -> list[Episode]:
    return [
        make_episode_preflight_oserror(f"Episode {index}", index) for index in (1, 2, 3)
    ]


def test_multi_download_isolates_preflight_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    real_full_path = downloader_module._episode_full_path

    def flaky_full_path(
        episode: Any, path: Path, episode_path: str, ep_year: int | None
    ) -> Path:
        if episode.name == "Episode 2":
            raise OSError("Too many levels of symbolic links")
        return real_full_path(episode, path, episode_path, ep_year)

    monkeypatch.setattr(downloader_module, "_episode_full_path", flaky_full_path)

    results = multi_download(make_batch(), tmp_path, concurrent_downloads={"video": 3})

    assert results == [True, False, True]
    assert (tmp_path / "Episode 1.mp4").exists()
    assert not (tmp_path / "Episode 2.mp4").exists()
    assert (tmp_path / "Episode 3.mp4").exists()
    assert len(fake.instances) == 2


def test_download_returns_false_on_preflight_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    def broken_full_path(*args: Any, **kwargs: Any) -> Path:
        raise OSError("Too many levels of symbolic links")

    monkeypatch.setattr(downloader_module, "_episode_full_path", broken_full_path)

    assert download(make_episode_preflight_oserror("Episode 1", 1), tmp_path) is False
    assert fake.instances == []


def test_download_returns_false_when_output_scan_raises_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    real_iterdir = Path.iterdir

    def denied_iterdir(self: Path) -> Any:
        if self == tmp_path:
            raise PermissionError("Permission denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", denied_iterdir)

    assert download(make_episode_preflight_oserror("Episode 1", 1), tmp_path) is False
    assert fake.instances == []


def test_download_returns_false_when_empty_output_unlink_raises_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    (tmp_path / "Episode 1.mp4").write_bytes(b"")
    real_unlink = Path.unlink

    def denied_unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name == "Episode 1.mp4":
            raise PermissionError("Permission denied")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", denied_unlink)

    assert download(make_episode_preflight_oserror("Episode 1", 1), tmp_path) is False
    assert fake.instances == []


def test_multi_download_keeps_partial_bilan_on_episode_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def flaky_download(episode: Episode, *args: Any, **kwargs: Any) -> bool:
        if episode.name == "Episode 2":
            raise OSError("Input/output error")
        return True

    monkeypatch.setattr(downloader_module, "download", flaky_download)

    results = multi_download(make_batch(), tmp_path, concurrent_downloads={"video": 3})

    assert results == [True, False, True]


# --- A retry must credit session output. ---

PLAYER_URL_RETRY_SESSION = "https://player.example/video-1"
SECOND_PLAYER_URL = "https://player.example/video-2"
RETRYABLE = "HTTPError 503: Service Temporarily Unavailable"
CONTINUE = "Unsupported URL"


def make_episode_retry_session(urls: list[str]) -> Episode:
    return Episode(
        Languages(vostfr=Players(urls)),
        series_name="Fake Series",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )


def make_write_then_fail_youtube_dl(first_error: str) -> type[Any]:
    """First call writes the output then raises; later calls honour
    ``overwrites=False`` and skip the existing file with exit 0."""

    class WriteThenFailYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params
            self.urls: list[str] = []
            WriteThenFailYoutubeDL.instances.append(self)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

        def download(self, urls: list[str]) -> int:
            self.urls = list(urls)
            target = Path(self.params["outtmpl"].removesuffix(".%(ext)s") + ".mp4")
            if target.exists():
                return 0
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(FAKE_PAYLOAD)
            raise downloader_module.DownloadError(first_error)

    return WriteThenFailYoutubeDL


def test_retry_after_write_then_retryable_error_is_success(
    monkeypatch, tmp_path
) -> None:
    neighbour = tmp_path / "Episode 1.sample.mkv"
    neighbour.write_bytes(b"pre-existing neighbour")
    fake = make_write_then_fail_youtube_dl(RETRYABLE)
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    monkeypatch.setattr(downloader_module.time, "sleep", lambda _delay: None)

    result = download(make_episode_retry_session([PLAYER_URL_RETRY_SESSION]), tmp_path)

    assert result is True
    assert len(fake.instances) == 2
    assert (tmp_path / "Episode 1.mp4").read_bytes() == FAKE_PAYLOAD
    assert neighbour.read_bytes() == b"pre-existing neighbour"


def test_output_from_earlier_player_counts_for_next_player(
    monkeypatch, tmp_path
) -> None:
    neighbour = tmp_path / "Episode 1.sample.mkv"
    neighbour.write_bytes(b"pre-existing neighbour")
    fake = make_write_then_fail_youtube_dl(CONTINUE)
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    result = download(
        make_episode_retry_session([PLAYER_URL_RETRY_SESSION, SECOND_PLAYER_URL]),
        tmp_path,
    )

    assert result is True
    assert sorted(instance.urls[0] for instance in fake.instances) == [
        PLAYER_URL_RETRY_SESSION,
        SECOND_PLAYER_URL,
    ]
    assert (tmp_path / "Episode 1.mp4").read_bytes() == FAKE_PAYLOAD
    assert neighbour.read_bytes() == b"pre-existing neighbour"


def test_preexisting_neighbours_alone_stay_protected_after_retry(
    monkeypatch, tmp_path
) -> None:
    exact_neighbour = tmp_path / "Episode 1.mkv"
    exact_neighbour.write_bytes(b"already there")
    infix_neighbour = tmp_path / "Episode 1.sample.mkv"
    infix_neighbour.write_bytes(b"sample")

    class FailThenSkipYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params
            FailThenSkipYoutubeDL.instances.append(self)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

        def download(self, urls: list[str]) -> int:
            if len(FailThenSkipYoutubeDL.instances) == 1:
                raise downloader_module.DownloadError(RETRYABLE)
            # overwrites=False: the pre-existing file is skipped.
            return 0

    monkeypatch.setattr(downloader_module, "YoutubeDL", FailThenSkipYoutubeDL)
    monkeypatch.setattr(downloader_module.time, "sleep", lambda _delay: None)

    result = download(make_episode_retry_session([PLAYER_URL_RETRY_SESSION]), tmp_path)

    assert result is False
    assert len(FailThenSkipYoutubeDL.instances) == 2
    assert exact_neighbour.read_bytes() == b"already there"
    assert infix_neighbour.read_bytes() == b"sample"


# --- Download success needs a media allowlist. ---

PLAYER_URL_MEDIA_ALLOWLIST = "https://player.example/video-1"


def make_episode_media_allowlist():
    return Episode(
        Languages(vostfr=Players([PLAYER_URL_MEDIA_ALLOWLIST])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )


def make_writing_youtube_dl(filename: str):
    """Fake yt-dlp writing one named non-empty file, exit code 0."""

    class WritingYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params):
            self.params = params
            WritingYoutubeDL.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def download(self, urls):
            target = Path(self.params["outtmpl"]).parent / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"not-necessarily-a-video")
            return 0

    return WritingYoutubeDL


@pytest.mark.parametrize("extension", ["html", "bin", "exe", "txt"])
def test_non_media_output_is_not_success(monkeypatch, tmp_path, extension):
    fake = make_writing_youtube_dl(f"Episode 1.{extension}")
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode_media_allowlist(), tmp_path) is False
    # The file is left alone: only the verdict changes.
    assert (tmp_path / f"Episode 1.{extension}").read_bytes()


@pytest.mark.parametrize("extension", ["mkv", "mp4", "f4v"])
def test_media_output_is_success(monkeypatch, tmp_path, extension):
    fake = make_writing_youtube_dl(f"Episode 1.{extension}")
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode_media_allowlist(), tmp_path) is True


def test_media_and_sidecar_extensions_are_disjoint():
    # Sidecars can never become success by joining the allowlist.
    assert not (
        downloader_module._MEDIA_EXTENSIONS & downloader_module._SIDECAR_EXTENSIONS
    )


# --- A symlinked exact output must not be followed. ---

PLAYER_URL_SYMLINK_OUTPUT = "https://player.example/video-1"
PAYLOAD = b"fake-video-bytes"


def make_episode_symlink_output() -> Episode:
    return Episode(
        Languages(vostfr=Players([PLAYER_URL_SYMLINK_OUTPUT])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )


def plant_symlink(link: Path, target: Path, *, is_dir: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=is_dir)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted here")


@pytest.fixture
def layout(tmp_path: Path) -> tuple[Path, Path]:
    downloads = tmp_path / "downloads"
    outside = tmp_path / "outside"
    downloads.mkdir()
    outside.mkdir()
    return downloads, outside


def test_dangling_symlink_output_is_refused_before_attempt(monkeypatch, layout):
    downloads, outside = layout
    victim = outside / "victim.mp4"
    link = downloads / "Episode 1.mp4"
    plant_symlink(link, victim)
    fake = make_fake_youtube_dl(payload=PAYLOAD)
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode_symlink_output(), downloads) is False
    # Refused before the attempt: yt-dlp never ran, the outside file
    # was never created, and the link itself was left in place.
    assert fake.instances == []
    assert not victim.exists()
    assert link.is_symlink()


def test_symlink_to_existing_outside_file_is_not_truncated(monkeypatch, layout):
    downloads, outside = layout
    victim = outside / "victim.mp4"
    victim.write_bytes(b"original-outside-bytes")
    link = downloads / "Episode 1.mp4"
    plant_symlink(link, victim)
    fake = make_fake_youtube_dl(payload=PAYLOAD)
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode_symlink_output(), downloads) is False
    assert fake.instances == []
    assert victim.read_bytes() == b"original-outside-bytes"
    assert link.is_symlink()


@pytest.mark.parametrize(
    "name",
    [
        "Episode 1.mkv",  # another media container yt-dlp may pick
        "Episode 1.mp4.part",  # partial download
        "Episode 1.mp4.ytdl",  # yt-dlp resume state
        "Episode 1.part",
        "Episode 1.ytdl",
        "Episode 1.srt",  # sidecars
        "Episode 1.en.vtt",
        "Episode 1.info.json",
        "Episode 1.jpg",
    ],
)
def test_symlinked_exact_output_names_are_refused(monkeypatch, layout, name):
    downloads, outside = layout
    victim = outside / "victim"
    plant_symlink(downloads / name, victim)
    fake = make_fake_youtube_dl(payload=PAYLOAD)
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode_symlink_output(), downloads) is False
    assert fake.instances == []
    assert not victim.exists()
    assert (downloads / name).is_symlink()


def test_symlink_logic_without_symlink_privilege(monkeypatch, layout):
    # Where creating a symlink needs a privilege the test runner may
    # not have, the refusal logic itself is still exercised: a
    # lexisting exact output reported as a symlink must refuse the
    # attempt before yt-dlp is constructed.
    downloads, _outside = layout
    planted = downloads / "Episode 1.mp4"
    planted.write_bytes(b"")
    real_is_symlink = Path.is_symlink
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda self: self.name == planted.name or real_is_symlink(self),
    )
    fake = make_fake_youtube_dl(payload=PAYLOAD)
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode_symlink_output(), downloads) is False
    assert fake.instances == []
    assert planted.read_bytes() == b""


def test_product_that_is_a_symlink_is_not_success(monkeypatch, layout):
    # The link appears during the attempt (nothing to refuse before
    # it): the produced name is a symlink to a non-empty outside
    # file, so the after-check must not count it as success.
    downloads, outside = layout
    victim = outside / "victim.mp4"
    victim.write_bytes(PAYLOAD)

    class PlantingYoutubeDL:
        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

        def download(self, urls: list[str]) -> int:
            stem = self.params["outtmpl"].removesuffix(".%(ext)s")
            plant_symlink(Path(stem + ".mp4"), victim)
            return 0

    monkeypatch.setattr(downloader_module, "YoutubeDL", PlantingYoutubeDL)

    assert download(make_episode_symlink_output(), downloads) is False
    assert victim.read_bytes() == PAYLOAD


def test_product_resolved_outside_output_folder_is_not_success(monkeypatch, layout):
    # The output folder itself is swapped for a symlink to an outside
    # folder during the attempt: the produced file is regular, but
    # resolved outside download_path, so it must not count.
    downloads, outside = layout
    (outside / "Episode 1.mp4").write_bytes(PAYLOAD)

    class SwappingYoutubeDL:
        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

        def download(self, urls: list[str]) -> int:
            stem = Path(self.params["outtmpl"].removesuffix(".%(ext)s"))
            plant_symlink(stem.parent, outside, is_dir=True)
            return 0

    monkeypatch.setattr(downloader_module, "YoutubeDL", SwappingYoutubeDL)

    assert (
        download(make_episode_symlink_output(), downloads, "{series}/{episode}")
        is False
    )


def test_normal_download_is_preserved(monkeypatch, layout):
    downloads, _outside = layout
    # An infix neighbour symlink is a user file, not an exact output:
    # it neither blocks nor is touched by the download.
    neighbour = downloads / "Episode 1.sample.mkv"
    plant_symlink(neighbour, downloads / "nowhere.mkv")
    fake = make_fake_youtube_dl(payload=PAYLOAD)
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode_symlink_output(), downloads) is True
    assert (downloads / "Episode 1.mp4").read_bytes() == PAYLOAD
    assert neighbour.is_symlink()


# --- Trailing-dot bans and download media extensions. ---

OUTCOMES = {
    "lien:11": "https://a.test/11",
    "lien:12": "https://b.test/12",
}
BAN = ["b.test."]


async def test_aconsume_ban_trailing_dot_without_prefer():
    episode = make_episode_trailing_dot_and_media(dict(OUTCOMES))
    urls = [url async for url in episode.aconsume_player(["VOSTFR"], BAN)]
    assert urls == ["https://a.test/11"]


async def test_aconsume_ban_trailing_dot_with_prefer():
    episode = make_episode_trailing_dot_and_media(dict(OUTCOMES))
    urls = [
        url
        async for url in episode.aconsume_player(
            ["VOSTFR"], BAN, prefer_players=["a.test"]
        )
    ]
    assert urls == ["https://a.test/11"]


def test_consume_ban_trailing_dot_sync():
    episode = make_episode_trailing_dot_and_media(dict(OUTCOMES))
    urls = list(episode.consume_player(["VOSTFR"], ban_players=BAN))
    assert urls == ["https://a.test/11"]


def test_ban_matches_trailing_dot_url_host():
    players = Players(["https://a.test/1", "https://b.test./2"])
    assert players.sort_and_filter([], ["b.test"]) == ["https://a.test/1"]


def test_prefer_trailing_dot_ranks_host_first():
    players = Players(["https://a.test/1", "https://b.test/2", "https://c.test/3"])
    assert players.sort_and_filter(["c.test."], []) == [
        "https://c.test/3",
        "https://b.test/2",
        "https://a.test/1",
    ]


def _download_episode() -> Episode:
    return Episode(
        Languages(vostfr=Players(["https://player.example/video-1"])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )


def _writing_youtube_dl(filename: str) -> type[Any]:
    """Fake yt-dlp writing one named file, exit code 0."""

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
            target = Path(self.params["outtmpl"]).parent / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(FAKE_PAYLOAD)
            return 0

    return WritingYoutubeDL


@pytest.mark.parametrize(
    "extension", ["m4b", "oga", "ac3", "eac3", "dts", "aiff", "mp2"]
)
def test_download_audio_container_extension_is_success(
    monkeypatch, tmp_path, extension
):
    fake = _writing_youtube_dl(f"Episode 1.{extension}")
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    assert download(_download_episode(), tmp_path) is True
    assert (tmp_path / f"Episode 1.{extension}").read_bytes() == FAKE_PAYLOAD


@pytest.mark.parametrize("sidecar", ["srt", "txt", "json", "jpg"])
def test_download_sidecar_extension_is_not_success(monkeypatch, tmp_path, sidecar):
    fake = _writing_youtube_dl(f"Episode 1.{sidecar}")
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    assert download(_download_episode(), tmp_path) is False


# --- Year parentheses and percent-encoded names. ---

PLAYER_URL_OUTPUT_NAMES = "https://player.example/video-1"


@pytest.mark.parametrize(
    ("ep_year", "series_dir"),
    [(2002, "Naruto (2002)"), (None, "Naruto")],
)
def test_download_release_year_parentheses(monkeypatch, tmp_path, ep_year, series_dir):
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episode = Episode(
        Languages(vostfr=Players([PLAYER_URL_OUTPUT_NAMES])),
        series_name="Naruto",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )

    result = download(
        episode,
        tmp_path,
        episode_path="{series}{release_year_parentheses}/{episode}",
        ep_year=ep_year,
    )

    assert result is True
    outtmpl = fake.instances[0].params["outtmpl"]
    assert outtmpl == str(tmp_path / series_dir / "Episode 1") + ".%(ext)s"


async def test_names_from_url_segments_are_percent_decoded():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    ) as client:
        season = Season(
            "https://example.test/catalogue/mon%20anime/saison%201/",
            client=client,
        )
        catalogue = Catalogue(
            "https://example.test/catalogue/caf%C3%A9%20anime/",
            client=client,
        )
    assert season.name == "saison 1"
    assert season.series_name == "mon anime"
    assert catalogue.name == "caf\u00e9 anime"


# --- A rate limit must not lose the partial summary. ---


async def test_play_rate_limit_prints_partial_summary_and_reraises(
    monkeypatch: pytest.MonkeyPatch,
):
    recording = RecordingConsole()
    monkeypatch.setattr(play_menu, "console", recording, raising=False)
    commands: list[list[str]] = []

    def fake_open(command: list[str]) -> FakeProcess:
        commands.append(list(command))
        return FakeProcess(0)

    monkeypatch.setattr(internal_player, "open_silent_process", fake_open)
    monkeypatch.setattr(
        config_module, "config", make_config(["fake-player"]), raising=False
    )
    episodes = [
        make_episode_rate_limit_summary(
            {"lien:11": "https://video.test/1"}, name="Episode 1", index=1
        ),
        make_episode_rate_limit_summary(
            {"lien:21": LinkError("absent")}, name="Episode 2", index=2
        ),
        make_episode_rate_limit_summary(
            {"lien:31": RateLimitedError("Retry-After: 60")},
            name="Episode 3",
            index=3,
        ),
        make_episode_rate_limit_summary(
            {"lien:41": "https://video.test/4"}, name="Episode 4", index=4
        ),
    ]

    with pytest.raises(RateLimitedError, match="Retry-After: 60"):
        await play_menu.async_main(episodes)

    # Playback stopped at the rate limit: episode 4 was never attempted.
    assert commands == [["fake-player", "https://video.test/1"]]
    text = recording.text()
    assert "Rate limit" in text
    assert "Partial summary: 1 of 4 episode(s) played (Episode 1)" in text
    assert "failed: Episode 2" in text
    assert "not played: Episode 3, Episode 4" in text


def test_download_rate_limit_prints_partial_summary_and_reraises(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    output = io.StringIO()
    monkeypatch.setattr(
        downloader_module, "console", Console(file=output, width=200), raising=False
    )
    failing_url = "https://player.example/video-2"
    fake = make_fake_youtube_dl(failing_urls={failing_url})
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episodes: list[Episode] = [
        Episode(
            Languages(vostfr=Players(["https://player.example/video-1"])),
            series_name="Fake Series",
            season_name="Saison 1",
            _name="Episode 1",
            index=1,
        ),
        Episode(
            Languages(vostfr=Players([failing_url])),
            series_name="Fake Series",
            season_name="Saison 1",
            _name="Episode 2",
            index=2,
        ),
        make_episode_rate_limit_summary(
            {"lien:31": RateLimitedError("Retry-After: 60")},
            name="Episode 3",
            index=3,
        ),
    ]

    with pytest.raises(RateLimitedError, match="Retry-After: 60"):
        multi_download(episodes, tmp_path, concurrent_downloads={"video": 3})

    # The finished download is real and named in the partial summary.
    assert (tmp_path / "Episode 1.mp4").read_bytes() == FAKE_PAYLOAD
    text = output.getvalue()
    assert "Rate limit" in text
    assert "Partial summary: 1 of 3 episode(s) downloaded (Episode 1)" in text
    assert "not downloaded: Episode 2, Episode 3" in text
