"""URL and host safety validation.

Covers site_url normalisation, percent-encoded traversal refusal,
validation of card, image and player URLs, public URL rules, and
host/origin canonicalisation (default ports, trailing dots, UTS46).
"""

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import cast
from urllib.parse import quote, urlparse

import httpx
import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli import config as config_module
from anime_sama_api.cli import internal_player
from anime_sama_api.cli.downloader import download, sanitize_path_segment
from anime_sama_api.cli.internal_player import PlayerLaunchError
from anime_sama_api.episode import Episode, Languages, Players, _sort_and_filter
from anime_sama_api.link_resolver import LinkError, validate_url
from anime_sama_api.season import Season
from anime_sama_api.site_http import host_key
from anime_sama_api.top_level import AnimeSama, _origin_key
from anime_sama_api.utils import canonical_host, parse_http_url
from tests.helpers import make_config, make_fake_youtube_dl

# ---------------------------------------------------------------------------
# AnimeSama must guarantee a trailing slash on site_url.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("site_url", ["https://example.test", "https://example.test/"])
async def test_site_url_always_ends_with_slash(site_url):
    transport = httpx.MockTransport(lambda request: httpx.Response(200))
    async with httpx.AsyncClient(transport=transport) as client:
        api = AnimeSama(site_url, client=client)
    assert api.site_url == "https://example.test/"


@pytest.mark.asyncio
@pytest.mark.parametrize("site_url", ["https://example.test", "https://example.test/"])
async def test_search_catalogue_url_with_or_without_trailing_slash(site_url):
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, text="<html><body></body></html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = await AnimeSama(site_url, client=client).search("test")

    assert results == []
    assert requested == ["https://example.test/catalogue/?search=test"]


# ---------------------------------------------------------------------------
# Percent-encoded traversal bypassed the refusal.
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# New_episodes card URLs are validated.
# ---------------------------------------------------------------------------

SITE_URL = "https://example.test/"
FROZEN_NOW = datetime(2026, 12, 19, 18, 31)
VALID_IMAGE = "https://raw.githubusercontent.com/Anime-Sama/IMG/img/alpha.jpg"


def _card(name, href, image=VALID_IMAGE):
    return (
        f'<div class="as-carte" data-url="/catalogue/{name.lower()}/" '
        f'data-nom="{name}" data-img="{image}">'
        f'<a class="as-carte-lien" href="{href}">'
        '<span class="as-badge">Anime</span>'
        '<span class="as-drapeau">'
        '<img src="flag.png" alt="VOSTFR" title="VOSTFR"></span>'
        f"<h3>{name}</h3>"
        '<div class="as-carte-info"><span>S1 Episode 1</span>'
        '<span class="as-carte-temps">19/12/2026 17:20</span>'
        "</div></a></div>"
    )


def _parse(html):
    api = AnimeSama(SITE_URL)
    return list(api._yield_release_episodes_from(html, now=FROZEN_NOW))


VALID_CARD = _card("Alpha", "/catalogue/alpha/saison1/vostfr/")


@pytest.mark.parametrize(
    "href",
    [
        "javascript:alert(1)",
        "data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==",
        "file:///etc/passwd",
        "https://evil.test/catalogue/evil/saison1/vostfr/",
        "//evil.test/catalogue/evil/saison1/vostfr/",
        "https://example.test@evil.test/catalogue/evil/",
        "http://example.test/catalogue/alpha/saison1/vostfr/",
        "https://example.test:badport/catalogue/alpha/",
        "\\\\evil.test\\catalogue\\evil\\",
    ],
)
def test_new_episodes_skips_invalid_or_cross_origin_page_url(href, caplog):
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
        episodes = _parse(_card("Trap", href) + VALID_CARD)

    assert [episode.series_name for episode in episodes] == ["Alpha"]
    assert episodes[0].page_url == (
        "https://example.test/catalogue/alpha/saison1/vostfr/"
    )
    assert "skipping" in caplog.text


@pytest.mark.parametrize(
    "image",
    [
        "javascript:alert(1)",
        "data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=",
        "file:///etc/passwd",
        "https://user:secret@cdn.test/alpha.jpg",
        "https://cdn.test/alpha .jpg",
    ],
)
def test_new_episodes_skips_invalid_image_url(image, caplog):
    trap = _card("Trap", "/catalogue/trap/saison1/vostfr/", image=image)
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
        episodes = _parse(trap + VALID_CARD)

    assert [episode.series_name for episode in episodes] == ["Alpha"]
    assert episodes[0].image_url == VALID_IMAGE
    assert "skipping" in caplog.text


@pytest.mark.parametrize(
    ("href", "image", "expected_page", "expected_image"),
    [
        (
            "https://example.test/catalogue/alpha/saison1/vostfr/",
            VALID_IMAGE,
            "https://example.test/catalogue/alpha/saison1/vostfr/",
            VALID_IMAGE,
        ),
        (
            "/catalogue/alpha/saison1/vostfr/",
            "/img/alpha.jpg",
            "https://example.test/catalogue/alpha/saison1/vostfr/",
            "https://example.test/img/alpha.jpg",
        ),
        (
            "catalogue/alpha/saison1/vostfr/",
            "//cdn.test/alpha.jpg",
            "https://example.test/catalogue/alpha/saison1/vostfr/",
            "https://cdn.test/alpha.jpg",
        ),
        (
            "/catalogue/alpha/saison1/vostfr/",
            "",
            "https://example.test/catalogue/alpha/saison1/vostfr/",
            "",
        ),
    ],
)
def test_new_episodes_keeps_valid_urls(href, image, expected_page, expected_image):
    episodes = _parse(_card("Alpha", href, image=image))

    assert [(episode.page_url, episode.image_url) for episode in episodes] == [
        (expected_page, expected_image)
    ]


@pytest.mark.asyncio
async def test_new_episodes_public_api_skips_trapped_cards(caplog):
    homepage = (
        "<!-- ajouts animes -->"
        + _card("TrapJs", "javascript:alert(1)")
        + _card(
            "TrapImg",
            "/catalogue/trapimg/saison1/vostfr/",
            image="javascript:alert(1)",
        )
        + VALID_CARD
    )

    def handler(request):
        return httpx.Response(200, text=homepage)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
            episodes = await AnimeSama(SITE_URL, client=client).new_episodes(
                now=FROZEN_NOW
            )

    assert [episode.series_name for episode in episodes] == ["Alpha"]
    assert caplog.text.count("skipping") == 2


# ---------------------------------------------------------------------------
# Trapped search cards and season links are skipped.
# ---------------------------------------------------------------------------

SITE_URL_TRAPPED_CARDS = "https://example.test/"


def _card_html(url: str, name: str) -> str:
    return (
        f'<div class="as-carte" data-url="{url}" '
        f'data-nom="{name}" data-img="https://example.test/{name}.jpg">'
        f"<h3>{name}</h3></div>"
    )


@pytest.mark.asyncio
async def test_search_skips_invalid_and_cross_origin_cards(caplog):
    page = (
        "<html><body>"
        + _card_html("/catalogue/alpha/", "Alpha")
        + _card_html("javascript:alert(1)", "TrapJs")
        + _card_html("https://evil.test/catalogue/evil/", "TrapCross")
        + _card_html("//evil.test/catalogue/proto/", "TrapProto")
        + _card_html("https://example.test/catalogue/gamma/", "Gamma")
        + _card_html("/catalogue/beta/?page=2", "TrapQuery")
        + _card_html("catalogue/beta/", "Beta")
        + "</body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=page)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with caplog.at_level(logging.WARNING):
            results = await AnimeSama(SITE_URL_TRAPPED_CARDS, client=client).search(
                "test"
            )

    assert [catalogue.name for catalogue in results] == ["Alpha", "Gamma", "Beta"]
    assert [catalogue.url for catalogue in results] == [
        "https://example.test/catalogue/alpha/",
        "https://example.test/catalogue/gamma/",
        "https://example.test/catalogue/beta/",
    ]
    assert caplog.text.count("skipping") == 4


@pytest.mark.asyncio
async def test_seasons_skips_non_relative_links(caplog):
    page = (
        '<script>panneauAnime("Saison 1", "saison1/vostfr");'
        'panneauAnime("Piege absolu", "https://evil.test/saison9/vostfr");'
        'panneauAnime("Piege chemin", "/catalogue/other/saison9/vostfr");'
        'panneauAnime("Piege parent", "../other/saison9/vostfr");'
        'panneauAnime("Piege js", "javascript:alert(1)/vostfr");'
        'panneauAnime("Saison 2", "saison2/vf");</script>'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=page)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/", name="Alpha", client=client
        )
        with caplog.at_level(logging.WARNING):
            seasons = await catalogue.seasons()

    assert [(season.name, season.url) for season in seasons] == [
        ("Saison 1", "https://example.test/catalogue/alpha/saison1/"),
        ("Saison 2", "https://example.test/catalogue/alpha/saison2/"),
    ]
    assert caplog.text.count("skipping") == 4


# ---------------------------------------------------------------------------
# Direct (non-``lien:``) players must be validated.
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Public URL validation was incomplete.
# ---------------------------------------------------------------------------

# Refused by every public entry point, whatever its own extra rules.
SHARED_BAD_URLS = [
    "https://user:pass@example.test/catalogue/one-piece/",
    "https://user@example.test/catalogue/one-piece/",
    "https://@example.test/catalogue/one-piece/",
    "https://:pass@example.test/catalogue/one-piece/",
    "https://example.test/catalogue/../admin/",
    "https://example.test/catalogue/./one-piece/",
    "https://example.test/catalogue/%2e%2e/admin/",
    "https://example.test/catalogue/%2E/one-piece/",
    "https://example.test/catalogue/.%2e/admin/",
    "https://exa mple.test/catalogue/one-piece/",
    "https://example.test/catalogue/one piece/",
    "https://example.test/catalogue/\tone-piece/",
    "https://example.test/catalogue/\x01one-piece/",
    "https://example.test\\catalogue\\one-piece\\",
    "https://::1/catalogue/one-piece/",
    "https://2001:db8::1/catalogue/one-piece/",
    "https://example.test:99999/catalogue/one-piece/",
    "https://example.test:bad/catalogue/one-piece/",
]


@pytest.mark.parametrize("url", SHARED_BAD_URLS)
def test_shared_bad_urls_refused_everywhere(url: str) -> None:
    with pytest.raises(ValueError, match="Invalid AnimeSama site URL"):
        AnimeSama(url)
    with pytest.raises(ValueError, match="Invalid Catalogue URL"):
        Catalogue(url)
    with pytest.raises(ValueError, match="Invalid Season URL"):
        Season(url)
    with pytest.raises(LinkError, match="Invalid player URL"):
        validate_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "not-a-url",
        "/catalogue/",
        "ftp://example.test/",
        "https://example.test/?q=1",
        "https://example.test/#top",
        "https://example.test/prefix?q=1",
    ],
)
def test_anime_sama_rejects_invalid_site_url(url: str) -> None:
    with pytest.raises(ValueError, match="Invalid AnimeSama site URL"):
        AnimeSama(url)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.test", "https://example.test/"),
        ("https://example.test/", "https://example.test/"),
        ("https://[::1]:8443", "https://[::1]:8443/"),
        ("https://example.test/prefix", "https://example.test/prefix/"),
    ],
)
async def test_anime_sama_accepts_valid_site_url(url: str, expected: str) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    ) as client:
        assert AnimeSama(url, client=client).site_url == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://player.example.test/embed/123?token=abc&x=1#frag",
        "https://[::1]:8443/embed/123",
        "https://player.example.test/v1.2/embed..x/",
    ],
)
def test_validate_url_keeps_legitimate_player_urls(url: str) -> None:
    assert validate_url(url) == url


def test_validate_url_non_string_keeps_its_error() -> None:
    with pytest.raises(LinkError, match="must be a string"):
        validate_url(None)


async def test_page_url_accepts_bracketed_ipv6() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    ) as client:
        season = Season(
            "https://[::1]:8443/catalogue/one-piece/saison1/", client=client
        )
    assert season.site_url == "https://[::1]:8443/"
    assert season.name == "saison1"


# ---------------------------------------------------------------------------
# Host/origin normalisation (offline).
# ---------------------------------------------------------------------------

NOW = datetime(2026, 12, 19, 18, 31)


def card(*, name, data_url, href=None, image="https://images.test/x.jpg"):
    href = href if href is not None else data_url
    return (
        f'<div class="as-carte" data-url="{data_url}" data-nom="{name}" '
        f'data-img="{image}">'
        f'<a class="as-carte-lien" href="{href}">'
        '<div class="as-carte-badges">'
        '<span class="as-badge">Anime</span>'
        '<span class="as-drapeau"><img title="VOSTFR"></span>'
        "</div>"
        '<div class="as-carte-texte">'
        f'<h3 class="as-carte-titre">{name}</h3>'
        '<div class="as-carte-info"><span>S1 Episode 12</span>'
        '<span class="as-carte-temps">19/12/2026 17:20</span></div>'
        "</div></a></div>"
    )


def catalogues(site_url, html):
    return list(AnimeSama(site_url)._yield_catalogues_from(html))


def releases(site_url, html):
    return list(AnimeSama(site_url)._yield_release_episodes_from(html, now=NOW))


def test_prefer_and_ban_hostnames_are_normalised():
    urls = ["https://c.test/1", "https://b.test/2", "https://a.test/3"]
    assert _sort_and_filter(urls, [" A.TEST "], [" B.Test "]) == [
        "https://a.test/3",
        "https://c.test/1",
    ]


@pytest.mark.parametrize(
    ("site_url", "card_url", "canonical_url"),
    [
        (
            "https://example.test/",
            "https://example.test:443/catalogue/x/",
            "https://example.test/catalogue/x/",
        ),
        (
            "http://example.test/",
            "http://example.test:80/catalogue/x/",
            "http://example.test/catalogue/x/",
        ),
        (
            "https://example.test:443/",
            "https://example.test/catalogue/x/",
            "https://example.test/catalogue/x/",
        ),
    ],
)
def test_search_card_with_default_port_is_same_origin(
    site_url, card_url, canonical_url
):
    found = catalogues(site_url, card(name="X", data_url=card_url))
    # Kept as same-origin; the catalogue URL is canonicalised
    # with the explicit default port dropped.
    assert [item.url for item in found] == [canonical_url]


def test_new_episode_with_default_port_is_same_origin():
    href = "https://example.test:443/catalogue/x/saison1/vostfr/"
    found = releases(
        "https://example.test/",
        card(name="X", data_url="/catalogue/x/", href=href),
    )
    assert [item.page_url for item in found] == [href]


def test_non_default_port_is_still_cross_origin():
    html = card(
        name="X",
        data_url="https://example.test:8443/catalogue/x/",
        href="https://example.test:8443/catalogue/x/saison1/vostfr/",
    )
    assert catalogues("https://example.test/", html) == []
    assert releases("https://example.test/", html) == []


def test_search_root_relative_card_keeps_site_prefix_absolute_unchanged():
    html = card(name="Rel", data_url="/catalogue/rel/", image="/img/rel.jpg") + card(
        name="Abs", data_url="https://example.test/catalogue/abs/"
    )
    found = catalogues("https://example.test/prefix", html)
    assert [item.url for item in found] == [
        "https://example.test/prefix/catalogue/rel/",
        "https://example.test/catalogue/abs/",
    ]
    assert found[0].image_url == "https://example.test/prefix/img/rel.jpg"


def test_new_episode_root_relative_keeps_site_prefix_absolute_unchanged():
    html = card(
        name="Rel",
        data_url="/catalogue/rel/",
        href="/catalogue/rel/saison1/vostfr/",
    ) + card(
        name="Abs",
        data_url="/catalogue/abs/",
        href="https://example.test/catalogue/abs/saison1/vostfr/",
    )
    found = releases("https://example.test/prefix/", html)
    assert [item.page_url for item in found] == [
        "https://example.test/prefix/catalogue/rel/saison1/vostfr/",
        "https://example.test/catalogue/abs/saison1/vostfr/",
    ]


def test_root_relative_card_already_prefixed_is_not_doubled():
    found = catalogues(
        "https://example.test/prefix/",
        card(name="X", data_url="/prefix/catalogue/x/"),
    )
    assert [item.url for item in found] == ["https://example.test/prefix/catalogue/x/"]


# ---------------------------------------------------------------------------
# Coherent host canonicalisation (offline).
# ---------------------------------------------------------------------------

NOW_HOST_CANONICALISATION = datetime(2026, 12, 23, 10, 38)


def card_host_canonicalisation(
    *, data_url, href=None, image="https://images.test/x.jpg"
):
    href = href if href is not None else data_url
    return (
        f'<div class="as-carte" data-url="{data_url}" data-nom="X" '
        f'data-img="{image}">'
        f'<a class="as-carte-lien" href="{href}">'
        '<div class="as-carte-badges">'
        '<span class="as-badge">Anime</span>'
        '<span class="as-drapeau"><img title="VOSTFR"></span>'
        "</div>"
        '<div class="as-carte-texte">'
        '<h3 class="as-carte-titre">X</h3>'
        '<div class="as-carte-info"><span>S1 Episode 12</span>'
        '<span class="as-carte-temps">23/12/2026 10:00</span></div>'
        "</div></a></div>"
    )


def catalogues_host_canonicalisation(site_url, html):
    return list(AnimeSama(site_url)._yield_catalogues_from(html))


def releases_host_canonicalisation(site_url, html):
    return list(
        AnimeSama(site_url)._yield_release_episodes_from(
            html, now=NOW_HOST_CANONICALISATION
        )
    )


@pytest.mark.parametrize(
    ("site_url", "card_url", "canonical_url"),
    [
        (
            "https://example.test/",
            "https://example.test./catalogue/x/",
            "https://example.test/catalogue/x/",
        ),
        (
            "https://example.test./",
            "https://example.test/catalogue/x/",
            "https://example.test/catalogue/x/",
        ),
        (
            "https://EXAMPLE.test/",
            "https://example.test.:443/catalogue/x/",
            "https://example.test/catalogue/x/",
        ),
        (
            "https://anime-sama.pw/",
            "https://anime-sama.pw./catalogue/x/",
            "https://anime-sama.pw/catalogue/x/",
        ),
    ],
)
def test_search_card_trailing_dot_is_same_origin(site_url, card_url, canonical_url):
    found = catalogues_host_canonicalisation(
        site_url, card_host_canonicalisation(data_url=card_url)
    )
    # The card is kept as same-origin, and the catalogue URL itself
    # is canonicalised, not kept as spelled.
    assert [item.url for item in found] == [canonical_url]


def test_new_episode_trailing_dot_is_same_origin():
    href = "https://example.test./catalogue/x/saison1/vostfr/"
    found = releases_host_canonicalisation(
        "https://example.test/",
        card_host_canonicalisation(data_url="/catalogue/x/", href=href),
    )
    assert [item.page_url for item in found] == [href]


@pytest.mark.parametrize(
    "card_url",
    [
        "https://other.test./catalogue/x/",
        "https://sub.example.test./catalogue/x/",
        "https://example.test.:8443/catalogue/x/",
    ],
)
def test_trailing_dot_does_not_make_another_origin_same(card_url):
    html = card_host_canonicalisation(
        data_url=card_url,
        href=card_url.replace("/catalogue/x/", "/catalogue/x/saison1/vostfr/"),
    )
    assert catalogues_host_canonicalisation("https://example.test/", html) == []
    assert releases_host_canonicalisation("https://example.test/", html) == []


@pytest.mark.parametrize(
    "url",
    [
        "https://.../catalogue/x/",
        "https://_/catalogue/x/",
        "https://%65xample.test/catalogue/x/",
        "https://example%2etest/catalogue/x/",
        "https://a..b/catalogue/x/",
        "https://example.test../catalogue/x/",
        "https://-bad.test/catalogue/x/",
        "https://bad-.test/catalogue/x/",
        "https://a_b.test/catalogue/x/",
        "https://xn--.test/catalogue/x/",
        # Alternative IPv4 forms: rejected, never rewritten.
        "https://127.1/catalogue/x/",
        "https://2130706433/catalogue/x/",
        "https://0x7f000001/catalogue/x/",
        "https://0177.0.0.1/catalogue/x/",
        "https://256.0.0.1/catalogue/x/",
        "https://1.2.3.4.5/catalogue/x/",
        # IPv6 zone IDs are not public hosts.
        "https://[fe80::1%25eth0]/catalogue/x/",
    ],
)
def test_public_url_rejects_invalid_hosts(url):
    assert parse_http_url(url) is None
    with pytest.raises(LinkError):
        validate_url(url)
    with pytest.raises(ValueError, match="Invalid"):
        AnimeSama(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://anime-sama.pw/catalogue/x/",
        "https://sub.anime-sama.pw:8443/catalogue/x/?a=1#frag",
        "https://example.test./catalogue/x/",
        "https://localhost:8000/catalogue/x/",
        "https://127.0.0.1/catalogue/x/",
        "https://127.0.0.1./catalogue/x/",
        "https://[::1]:8443/catalogue/x/",
        "https://[2001:db8::1]/catalogue/x/",
        "https://xn--mnchen-3ya.de/catalogue/x/",
        "https://münchen.de/catalogue/x/",
    ],
)
def test_public_url_keeps_legitimate_hosts(url):
    assert parse_http_url(url) is not None
    assert validate_url(url) == url


def test_search_card_with_invalid_image_host_is_skipped():
    html = card_host_canonicalisation(
        data_url="/catalogue/x/", image="https://.../x.jpg"
    )
    assert catalogues_host_canonicalisation("https://example.test/", html) == []


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("https://EXAMPLE.test./x", "https://example.test/x"),
        ("https://münchen.de/x", "https://xn--mnchen-3ya.de/x"),
        ("https://127.0.0.1./x", "https://127.0.0.1/x"),
        ("https://[0:0:0:0:0:0:0:1]/x", "https://[::1]/x"),
        ("https://example.test:443/x", "https://example.test/x"),
    ],
)
def test_origin_and_host_key_share_one_canonical_host(left, right):
    assert host_key(left) == host_key(right)
    assert host_key(left) is not None
    assert _origin_key(urlparse(left)) == _origin_key(urlparse(right))


@pytest.mark.parametrize(
    "url",
    ["https://.../x", "https://_/x", "https://%65xample.test/x", "https://127.1/x"],
)
def test_invalid_host_matches_no_origin(url):
    assert host_key(url) is None
    assert _origin_key(urlparse(url)) is None


def test_resolved_origin_is_canonical_or_none():
    from anime_sama_api.top_level import _origin

    assert _origin("https://user@EXAMPLE.test.:8443/path") == (
        "https://example.test:8443/"
    )
    assert _origin("https://[0:0:0:0:0:0:0:1]/path") == "https://[::1]/"
    assert _origin("https://.../path") is None
    assert _origin("https://127.1/path") is None


def test_absurd_digit_label_is_rejected_not_crashing():
    assert parse_http_url(f"https://{'9' * 5000}.0.0.1/x") is None
    assert host_key(f"https://{'9' * 5000}/x") is None


# ---------------------------------------------------------------------------
# UTS46 (non-transitional) host canonicalisation.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("hostname", "expected"),
    [
        ("ß.de", "xn--zca.de"),
        ("xn--zca.de", "xn--zca.de"),
        ("XN--ZCA.DE.", "xn--zca.de"),
        ("ß.de.", "xn--zca.de"),
        ("ss.de", "ss.de"),
        ("ﬁ.de", "fi.de"),
        ("münchen.de", "xn--mnchen-3ya.de"),
        ("xn--mnchen-3ya.de", "xn--mnchen-3ya.de"),
        ("anime-sama.pw", "anime-sama.pw"),
        ("localhost", "localhost"),
        ("example.test.", "example.test"),
        ("127.0.0.1", "127.0.0.1"),
        ("127.0.0.1.", "127.0.0.1"),
        ("::1", "::1"),
        ("2001:db8::1", "2001:db8::1"),
    ],
)
def test_canonical_host_uts46(hostname, expected):
    assert canonical_host(hostname) == expected


def test_sharp_s_is_not_ss():
    assert canonical_host("ß.de") != canonical_host("ss.de")


@pytest.mark.parametrize(
    "hostname",
    [
        # A-labels that are not the UTS46 encoding of their U-label:
        # ﬁ maps to fi, so its raw punycode is not a valid host, and
        # a snowman is not a valid U-label at all.
        "xn--jm6c.de",
        "xn--n3h.de",
        "☃.de",
        # Invalid hosts stay invalid.
        "...",
        "_",
        "a_b.test",
        "%65xample.test",
        "a..b",
        "example.test..",
        "-bad.test",
        "bad-.test",
        "xn--.test",
        "127.1",
        "2130706433",
        "0x7f000001",
        "0177.0.0.1",
        "256.0.0.1",
        "1.2.3.4.5",
        "fe80::1%eth0",
        "a" * 64 + ".de",
        ".".join(["a" * 63] * 3 + ["a" * 62]),
        # Alternative IPv4 forms hidden behind UTS46 mapping.
        "127。1",
        "0177。0。0。1",
        "127.１",
        "0177.0.0.１",
        "0ｘ7f000001",
    ],
)
def test_canonical_host_rejects_invalid(hostname):
    assert canonical_host(hostname) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://ß.de/catalogue/x/",
        "https://xn--zca.de/catalogue/x/",
        "https://ﬁ.de/catalogue/x/",
        "https://münchen.de/catalogue/x/",
        "https://ss.de/catalogue/x/",
    ],
)
def test_parse_http_url_accepts_uts46_hosts(url):
    assert parse_http_url(url) is not None


@pytest.mark.parametrize(
    "url",
    [
        "https://xn--jm6c.de/catalogue/x/",
        "https://xn--n3h.de/catalogue/x/",
        "https://127。1/catalogue/x/",
        "https://.../catalogue/x/",
        "https://_/catalogue/x/",
    ],
)
def test_parse_http_url_rejects_invalid_hosts(url):
    assert parse_http_url(url) is None


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("https://ß.de/x", "https://xn--zca.de/x"),
        ("https://ﬁ.de/x", "https://fi.de/x"),
        ("https://münchen.de/x", "https://xn--mnchen-3ya.de/x"),
    ],
)
def test_host_key_and_origin_share_uts46_host(left, right):
    assert host_key(left) == host_key(right)
    assert host_key(left) is not None
    assert _origin_key(urlparse(left)) == _origin_key(urlparse(right))


def test_host_key_sharp_s_is_not_ss():
    assert host_key("https://ß.de/x") == "xn--zca.de"
    assert host_key("https://ß.de/x") != host_key("https://ss.de/x")


def card_uts46(data_url):
    return (
        f'<div class="as-carte" data-url="{data_url}" data-nom="X" '
        'data-img="https://images.test/x.jpg">'
        f'<a class="as-carte-lien" href="{data_url}">'
        '<div class="as-carte-badges">'
        '<span class="as-badge">Anime</span>'
        '<span class="as-drapeau"><img title="VOSTFR"></span>'
        "</div>"
        '<div class="as-carte-texte">'
        '<h3 class="as-carte-titre">X</h3>'
        '<div class="as-carte-info"><span>S1 Episode 12</span>'
        '<span class="as-carte-temps">23/12/2026 10:00</span></div>'
        "</div></a></div>"
    )


@pytest.mark.parametrize(
    ("site_url", "card_url"),
    [
        ("https://ß.de/", "https://xn--zca.de/catalogue/x/"),
        ("https://xn--zca.de/", "https://ß.de/catalogue/x/"),
    ],
)
def test_card_sharp_s_spellings_are_same_origin(site_url, card_url):
    found = list(AnimeSama(site_url)._yield_catalogues_from(card_uts46(card_url)))
    # Page URLs canonicalise their origin once, so
    # both spellings yield the one canonical (punycode) URL.
    assert [item.url for item in found] == ["https://xn--zca.de/catalogue/x/"]


def test_card_sharp_s_is_not_same_origin_as_ss():
    html = card_uts46("https://ß.de/catalogue/x/")
    assert list(AnimeSama("https://ss.de/")._yield_catalogues_from(html)) == []


# ---------------------------------------------------------------------------
# Search image validated, page URL canonical.
# ---------------------------------------------------------------------------

SITE_URL_SEARCH_IMAGE = "https://example.test/"
FROZEN_NOW_SEARCH_IMAGE = datetime(2026, 12, 19, 18, 31)
VALID_IMAGE_SEARCH = "https://raw.githubusercontent.com/Anime-Sama/IMG/img/alpha.jpg"


def _search_card(name, image):
    return (
        f'<div class="as-carte" data-url="/catalogue/{name.lower()}/" '
        f'data-nom="{name}" data-img="{image}">'
        f"<h3>{name}</h3></div>"
    )


def _episode_card(name, href):
    return (
        f'<div class="as-carte" data-url="/catalogue/{name.lower()}/" '
        f'data-nom="{name}" data-img="{VALID_IMAGE_SEARCH}">'
        f'<a class="as-carte-lien" href="{href}">'
        '<span class="as-badge">Anime</span>'
        '<span class="as-drapeau">'
        '<img src="flag.png" alt="VOSTFR" title="VOSTFR"></span>'
        f"<h3>{name}</h3>"
        '<div class="as-carte-info"><span>S1 Episode 1</span>'
        '<span class="as-carte-temps">19/12/2026 17:20</span>'
        "</div></a></div>"
    )


VALID_SEARCH_CARD = _search_card("Alpha", VALID_IMAGE_SEARCH)


@pytest.mark.parametrize(
    "image",
    [
        "javascript:alert(1)",
        "data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=",
        "file:///etc/passwd",
        "https://user:secret@cdn.test/alpha.jpg",
        "https://cdn.test/alpha .jpg",
        "https://cdn.test:badport/alpha.jpg",
        "\\\\evil.test\\alpha.jpg",
    ],
)
def test_search_skips_card_with_invalid_image_url(image, caplog):
    api = AnimeSama(SITE_URL_SEARCH_IMAGE)
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
        catalogues = list(
            api._yield_catalogues_from(_search_card("Trap", image) + VALID_SEARCH_CARD)
        )

    assert [catalogue.name for catalogue in catalogues] == ["Alpha"]
    assert catalogues[0].image_url == VALID_IMAGE_SEARCH
    assert "skipping" in caplog.text


@pytest.mark.parametrize(
    ("image", "expected"),
    [
        (VALID_IMAGE_SEARCH, VALID_IMAGE_SEARCH),
        ("/img/alpha.jpg", "https://example.test/img/alpha.jpg"),
        ("img/alpha.jpg", "https://example.test/img/alpha.jpg"),
        ("//cdn.test/alpha.jpg", "https://cdn.test/alpha.jpg"),
        ("https://cdn.test/alpha.jpg?v=1", "https://cdn.test/alpha.jpg?v=1"),
        ("", ""),
    ],
)
def test_search_keeps_and_resolves_valid_image_url(image, expected):
    api = AnimeSama(SITE_URL_SEARCH_IMAGE)
    catalogues = list(api._yield_catalogues_from(_search_card("Alpha", image)))

    assert [catalogue.image_url for catalogue in catalogues] == [expected]


@pytest.mark.asyncio
async def test_search_public_api_skips_javascript_image_card(caplog):
    page = _search_card("Trap", "javascript:alert(1)") + VALID_SEARCH_CARD

    def handler(request):
        return httpx.Response(200, text=page)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
            results = await AnimeSama(SITE_URL_SEARCH_IMAGE, client=client).search(
                "test"
            )

    assert [catalogue.name for catalogue in results] == ["Alpha"]
    assert "skipping" in caplog.text


@pytest.mark.parametrize(
    "href",
    [
        "/catalogue/alpha/saison1/vostfr/?utm_source=home",
        "/catalogue/alpha/saison1/vostfr/#episode-1",
        "/catalogue/alpha/saison1/vostfr/?utm_source=home#episode-1",
        "https://example.test/catalogue/alpha/saison1/vostfr/?a=1&b=2#frag",
    ],
)
def test_new_episodes_strips_query_and_fragment_from_page_url(href):
    api = AnimeSama(SITE_URL_SEARCH_IMAGE)
    episodes = list(
        api._yield_release_episodes_from(
            _episode_card("Alpha", href), now=FROZEN_NOW_SEARCH_IMAGE
        )
    )

    assert [episode.page_url for episode in episodes] == [
        "https://example.test/catalogue/alpha/saison1/vostfr/"
    ]
    # The RSS guid is page_url#language#episode: it must stay stable
    # and unambiguous whatever tracking the homepage href carried.
    episode = episodes[0]
    guid = f"{episode.page_url}#{episode.language}#{episode.episode_name}"
    assert guid == (
        "https://example.test/catalogue/alpha/saison1/vostfr/#VOSTFR#S1 Episode 1"
    )


def test_new_episodes_query_variants_share_one_page_url():
    api = AnimeSama(SITE_URL_SEARCH_IMAGE)
    html = _episode_card(
        "Alpha", "/catalogue/alpha/saison1/vostfr/?utm_source=a"
    ) + _episode_card("Alpha", "/catalogue/alpha/saison1/vostfr/?utm_source=b#x")
    episodes = list(api._yield_release_episodes_from(html, now=FROZEN_NOW_SEARCH_IMAGE))

    assert [episode.page_url for episode in episodes] == [
        "https://example.test/catalogue/alpha/saison1/vostfr/",
        "https://example.test/catalogue/alpha/saison1/vostfr/",
    ]
