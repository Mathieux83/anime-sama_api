"""Tour 5 vague 1 point 1: a symlinked exact output must not be followed.

A dangling symlink planted at ``<episode>.mp4`` (or a ``.part`` /
``.ytdl`` / sidecar name yt-dlp may write) inside ``download_path``
pointing outside it was invisible to the snapshot (``is_file()``
follows the link, the target does not exist yet), was not removed by
the empty-output cleanup, and yt-dlp opening it ``wb`` created the
outside file -- then the success check counted it and ``download``
returned True for a file written outside ``download_path``. The same
held for a link to an existing outside file (truncated through the
link). The download must refuse before the attempt, without
following or deleting the link, and a product that turns out to be a
symlink, or resolved outside the expected output folder, must never
count as success. A normal download is unchanged.
"""

from pathlib import Path
from typing import Any, ClassVar, Self

import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.cli.downloader import download
from anime_sama_api.episode import Episode, Languages, Players

PLAYER_URL = "https://player.example/video-1"
PAYLOAD = b"fake-video-bytes"


def make_episode() -> Episode:
    return Episode(
        Languages(vostfr=Players([PLAYER_URL])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )


def make_wb_youtube_dl() -> type[Any]:
    """Fake yt-dlp opening the exact ``.mp4`` output ``wb``.

    Like the real downloader writing through whatever already sits at
    the output name: a planted symlink is followed to its target.
    """

    class WbYoutubeDL:
        instances: ClassVar[list[Any]] = []

        def __init__(self, params: dict[str, Any]) -> None:
            self.params = params
            WbYoutubeDL.instances.append(self)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

        def download(self, urls: list[str]) -> int:
            stem = self.params["outtmpl"].removesuffix(".%(ext)s")
            target = Path(stem.replace("%%", "%") + ".mp4")
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("wb") as handle:
                handle.write(PAYLOAD)
            return 0

    return WbYoutubeDL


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
    fake = make_wb_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode(), downloads) is False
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
    fake = make_wb_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode(), downloads) is False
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
    fake = make_wb_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode(), downloads) is False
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
    fake = make_wb_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode(), downloads) is False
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

    assert download(make_episode(), downloads) is False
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

    assert download(make_episode(), downloads, "{series}/{episode}") is False


def test_normal_download_is_preserved(monkeypatch, layout):
    downloads, _outside = layout
    # An infix neighbour symlink is a user file, not an exact output:
    # it neither blocks nor is touched by the download.
    neighbour = downloads / "Episode 1.sample.mkv"
    plant_symlink(neighbour, downloads / "nowhere.mkv")
    fake = make_wb_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)

    assert download(make_episode(), downloads) is True
    assert (downloads / "Episode 1.mp4").read_bytes() == PAYLOAD
    assert neighbour.is_symlink()
