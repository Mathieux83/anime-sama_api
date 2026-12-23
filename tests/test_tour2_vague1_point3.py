"""Tour 2 vague 1 point 3: percent-encoded traversal bypassed the refusal.

`parse_http_url` only compared each once-decoded path segment to
`.`/`..`, so `%2e%2e%2fetc` decoded to `../etc` -- not equal to
`..` -- and was accepted: `Catalogue` derived the name
`../../etc` from `%2e%2e%2f%2e%2e%2fetc`. Double encoding
(`%252e%252e%252f`) and encoded backslashes (`%5c`) passed too.
Every name/path entry point now decodes repeatedly (bounded, failing
closed past the bound) and refuses -- or, for site-provided download
names, neutralizes -- traversal segments and encoded separators,
while legitimate percent names (`100%25` -> `100%`) keep working.
"""

import json
import logging
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli import config as config_module
from anime_sama_api.cli.downloader import download, sanitize_path_segment
from anime_sama_api.episode import Episode, Languages, Players
from anime_sama_api.link_resolver import LinkError, validate_url
from anime_sama_api.season import Season
from anime_sama_api.top_level import AnimeSama
from tests.helpers import make_fake_youtube_dl

PLAYER_URL = "https://player.example/video-1"

# One path segment hiding a traversal and/or an encoded separator,
# at one, two or three encoding layers.
BAD_SEGMENTS = [
    "%2e%2e%2fetc",
    "%2e%2e%5cetc",
    "..%2fetc",
    ".%2e%2fetc",
    "%252e%252e%252fetc",
    "%25252e%25252e%25252fetc",
    "%252e%252e",
    "a%2fb",
    "a%5cb",
    "a%252fb",
]


@pytest.mark.parametrize("segment", BAD_SEGMENTS)
def test_encoded_traversal_segment_refused_everywhere(segment: str) -> None:
    url = f"https://example.test/catalogue/{segment}/"
    with pytest.raises(ValueError, match="Invalid AnimeSama site URL"):
        AnimeSama(url)
    with pytest.raises(ValueError, match="Invalid Catalogue URL"):
        Catalogue(url)
    with pytest.raises(ValueError, match="Invalid Season URL"):
        Season(url)
    with pytest.raises(LinkError, match="Invalid player URL"):
        validate_url(url)


def test_deeply_encoded_traversal_fails_closed() -> None:
    segment = "../etc"
    for _ in range(7):
        segment = quote(segment, safe="")
    with pytest.raises(ValueError, match="Invalid Catalogue URL"):
        Catalogue(f"https://example.test/catalogue/{segment}/")


@pytest.mark.parametrize(
    ("segment", "expected_name"),
    [
        ("100%25", "100%"),
        ("100%25cool", "100%cool"),
        ("100%", "100%"),
        ("%25", "%"),
        ("50%2e5", "50.5"),
        ("embed..x", "embed..x"),
        ("one%20piece", "one piece"),
    ],
)
def test_legitimate_percent_names_kept(segment: str, expected_name: str) -> None:
    catalogue = Catalogue(f"https://example.test/catalogue/{segment}/")
    assert catalogue.name == expected_name
    assert validate_url(f"https://player.example.test/{segment}") == (
        f"https://player.example.test/{segment}"
    )


def test_encoded_slash_in_player_query_kept() -> None:
    url = "https://player.example.test/embed/100%25?next=%2e%2e%2fadmin"
    assert validate_url(url) == url


async def test_seasons_skips_encoded_traversal_links(caplog) -> None:
    page = (
        "<script>"
        'panneauAnime("Saison 1", "saison1/vostfr");'
        'panneauAnime("Piege encode", "%2e%2e%2fother/saison9/vostfr");'
        'panneauAnime("Piege separateur", "saison%2f9/vostfr");'
        'panneauAnime("Piege double", "%252e%252e%252fother/saison9/vf");'
        "</script>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=page)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/", name="Alpha", client=client
        )
        with caplog.at_level(logging.WARNING):
            seasons = await catalogue.seasons()

    assert [season.name for season in seasons] == ["Saison 1"]
    assert caplog.text.count("skipping") == 3


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("%2e%2e%2fetc", "__etc"),
        ("%252e%252e%252fetc", "__etc"),
        ("a%2fb", "a_b"),
        ("a%5cb", "a_b"),
        ("100%25", "100%25"),
        ("100%", "100%"),
        ("50%2e5", "50%2e5"),
    ],
)
def test_sanitized_segment_neutralizes_encoded_traversal(
    raw: str, expected: str
) -> None:
    assert sanitize_path_segment(raw) == expected


def test_sanitized_segment_deeply_encoded_stays_inert() -> None:
    raw = "../etc"
    for _ in range(7):
        raw = quote(raw, safe="")
    cleaned = sanitize_path_segment(raw)
    assert "/" not in cleaned
    assert "\\" not in cleaned
    assert ".." not in cleaned
    assert "%" not in cleaned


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


@pytest.mark.parametrize(
    "episode_path",
    [
        "%2e%2e%2f{episode}",
        "{series}/%252e%252e/{episode}",
        "a%2fb/{episode}",
        "{series}%5c..%5c{episode}",
    ],
)
def test_config_rejects_encoded_traversal_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, episode_path: str
) -> None:
    write_config(tmp_path, monkeypatch, episode_path)
    with pytest.raises(
        config_module.ConfigError, match=r"episode_path.*relative.*download_path"
    ):
        config_module.load_config()


@pytest.mark.parametrize("episode_path", ["100%25/{episode}", "50%/{episode}"])
def test_config_keeps_legitimate_percent_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, episode_path: str
) -> None:
    write_config(tmp_path, monkeypatch, episode_path)
    assert config_module.load_config().episode_path == episode_path


def make_episode(
    series_name: str = "Series",
    season_name: str = "Saison 1",
    name: str = "Episode 1",
) -> Episode:
    return Episode(
        Languages(vostfr=Players([PLAYER_URL])),
        series_name=series_name,
        season_name=season_name,
        _name=name,
    )


@pytest.mark.parametrize(
    "episode_path",
    ["%2e%2e%2f{episode}", "{series}/%252e%252e%252f{episode}"],
)
def test_download_refuses_encoded_traversal_template(
    monkeypatch, tmp_path: Path, episode_path: str
) -> None:
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    with pytest.raises(ValueError, match=r"episode_path.*download_path"):
        download(make_episode(), tmp_path, episode_path=episode_path)
    assert fake.instances == []


def test_download_with_encoded_hostile_names_stays_inside(monkeypatch, tmp_path):
    fake = make_fake_youtube_dl()
    monkeypatch.setattr(downloader_module, "YoutubeDL", fake)
    episode = make_episode(
        series_name="%2e%2e%2fevil-series",
        season_name="%252e%252e%252fevil-season",
        name="a%2fb",
    )
    result = download(episode, tmp_path, episode_path="{series}/{season}/{episode}")
    assert result is True
    produced = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert len(produced) == 1
    assert produced[0].is_relative_to(tmp_path)
    outtmpl = fake.instances[0].params["outtmpl"]
    assert ".." not in outtmpl
    assert "%2e" not in outtmpl.lower()
    assert "%2f" not in outtmpl.lower()
