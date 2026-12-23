"""Tour 2 vague 1 point 2: URL redaction must cover every display path.

Constructor ``ValueError`` messages, ``find_site_url`` / search /
season-link logs, the resolved origin (and its on-disk cache), the
synchronous episode resolution warning and yt-dlp retry messages
printed raw URLs, leaking userinfo and query secrets into logs, bug
reports and ``last_site_url.json``.
"""

import json
import logging

import httpx
import pytest

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api import top_level
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli.downloader import download
from anime_sama_api.episode import Episode, Languages, Players
from anime_sama_api.link_resolver import LinkError
from anime_sama_api.season import Season
from anime_sama_api.top_level import AnimeSama, find_site_url
from tests.helpers import make_episode, make_sleep_recorder

SECRET = "s3cr3t-pass"
QUERY_SECRET = "t0ken-value"
HOMEPAGE = (
    "<html><head><title>Anime-Sama</title></head>"
    '<body><a href="/catalogue/">Catalogue</a></body></html>'
)


def assert_no_secret(text: str) -> None:
    assert SECRET not in text
    assert QUERY_SECRET not in text
    assert "user:" not in text


@pytest.mark.parametrize("factory", [Catalogue, Season, AnimeSama])
def test_constructor_error_redacts_userinfo_query_and_fragment(factory):
    url = f"https://user:{SECRET}@example.test/catalogue/x/?t={QUERY_SECRET}#frag"

    with pytest.raises(ValueError) as excinfo:
        factory(url)

    message = str(excinfo.value)
    assert "https://example.test/catalogue/x/" in message
    assert_no_secret(message)


@pytest.mark.parametrize("factory", [Catalogue, Season, AnimeSama])
def test_constructor_error_redacts_relative_query(factory):
    with pytest.raises(ValueError) as excinfo:
        factory(f"catalogue/x/?t={QUERY_SECRET}")

    assert_no_secret(str(excinfo.value))


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            f"https://user:{SECRET}@example.test/path?t={QUERY_SECRET}",
            "https://example.test/",
        ),
        ("https://user@example.test:8443/path", "https://example.test:8443/"),
        ("https://[2001:db8::1]:8443/path", "https://[2001:db8::1]:8443/"),
        ("https://example.test:99999/path", None),
        ("https://[::1/path", None),
        ("ftp://example.test/path", None),
        ("/relative/path", None),
    ],
)
def test_origin_rebuilt_from_hostname_and_port_only(url, expected):
    assert top_level._origin(url) == expected


def _write_cache(path, url):
    path.write_text(
        json.dumps({"url": url, "resolved_at": "2026-12-19T12:00:00+00:00"}),
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_find_site_url_provider_userinfo_never_reaches_result_or_cache(tmp_path):
    _delays, fake_sleep = make_sleep_recorder()
    cache_path = tmp_path / "last_site_url.json"
    provider_page = (
        f'<a href="https://user:{SECRET}@anime-sama.tv/?t={QUERY_SECRET}">'
        "Acceder a Anime-Sama</a>"
    )

    def handler(request):
        if request.url.host == "anime-sama.pw":
            return httpx.Response(200, text=provider_page)
        return httpx.Response(200, text=HOMEPAGE)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(client, cache_path=cache_path, sleep=fake_sleep)

    assert url == "https://anime-sama.tv/"
    assert_no_secret(cache_path.read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_find_site_url_cached_userinfo_is_cleaned_and_cache_rewritten(tmp_path):
    _delays, fake_sleep = make_sleep_recorder()
    cache_path = tmp_path / "last_site_url.json"
    _write_cache(
        cache_path, f"https://user:{SECRET}@anime-sama.tv/old?t={QUERY_SECRET}"
    )

    def handler(request):
        if request.url.host == "anime-sama.pw":
            return httpx.Response(500, text="provider down")
        return httpx.Response(200, text=HOMEPAGE)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(client, cache_path=cache_path, sleep=fake_sleep)

    assert url == "https://anime-sama.tv/"
    cached_text = cache_path.read_text(encoding="utf-8")
    assert json.loads(cached_text)["url"] == "https://anime-sama.tv/"
    assert_no_secret(cached_text)


@pytest.mark.asyncio
async def test_find_site_url_cycle_log_redacts_url(tmp_path, caplog):
    _delays, fake_sleep = make_sleep_recorder()
    pages = {
        "/a": f"https://user:{SECRET}@provider.test/b?t={QUERY_SECRET}",
        "/b": f"https://user:{SECRET}@provider.test/a?t={QUERY_SECRET}",
    }

    def handler(request):
        href = pages[request.url.path]
        return httpx.Response(200, text=f'<a href="{href}">Acceder a Anime-Sama</a>')

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
            url = await find_site_url(
                client,
                provider_url=f"https://user:{SECRET}@provider.test/a?t={QUERY_SECRET}",
                cache_path=tmp_path / "last_site_url.json",
                sleep=fake_sleep,
            )

    assert url is None
    assert "https://provider.test/a" in caplog.text
    assert_no_secret(caplog.text)


@pytest.mark.asyncio
async def test_find_site_url_unreachable_and_too_many_hops_logs_redact(
    tmp_path, caplog
):
    _delays, fake_sleep = make_sleep_recorder()
    provider_url = f"https://user:{SECRET}@provider.test/start?t={QUERY_SECRET}"

    def unreachable(request):
        raise httpx.ConnectError("boom", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(unreachable)) as client:
        with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
            url = await find_site_url(
                client,
                provider_url=provider_url,
                cache_path=tmp_path / "last_site_url.json",
                sleep=fake_sleep,
            )

    assert url is None
    assert "https://provider.test/start" in caplog.text
    assert_no_secret(caplog.text)

    caplog.clear()

    def chain(request):
        step = int(request.url.path.removeprefix("/p"))
        href = f"https://user:{SECRET}@provider.test/p{step + 1}?t={QUERY_SECRET}"
        return httpx.Response(200, text=f'<a href="{href}">Acceder a Anime-Sama</a>')

    async with httpx.AsyncClient(transport=httpx.MockTransport(chain)) as client:
        with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
            url = await find_site_url(
                client,
                provider_url=f"https://user:{SECRET}@provider.test/p0?t={QUERY_SECRET}",
                cache_path=tmp_path / "last_site_url.json",
                sleep=fake_sleep,
            )

    assert url is None
    assert "too many hops from https://provider.test/p0" in caplog.text
    assert_no_secret(caplog.text)


@pytest.mark.asyncio
async def test_find_site_url_cached_non_homepage_log_redacts(tmp_path, caplog):
    _delays, fake_sleep = make_sleep_recorder()
    cache_path = tmp_path / "last_site_url.json"
    _write_cache(cache_path, f"https://user:{SECRET}@anime-sama.tv/?t={QUERY_SECRET}")

    def handler(request):
        if request.url.host == "anime-sama.pw":
            return httpx.Response(500, text="provider down")
        return httpx.Response(200, text="<html><body>parked</body></html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
            url = await find_site_url(client, cache_path=cache_path, sleep=fake_sleep)

    assert url is None
    assert "https://anime-sama.tv/" in caplog.text
    assert_no_secret(caplog.text)


@pytest.mark.asyncio
async def test_search_logs_redact_card_urls(caplog):
    page = (
        "<html><body>"
        '<div class="as-carte" data-url="/catalogue/alpha/" data-nom="Alpha">'
        "<h3>Alpha</h3></div>"
        f'<div class="as-carte" '
        f'data-url="https://user:{SECRET}@evil.test/catalogue/evil/?t={QUERY_SECRET}" '
        'data-nom="TrapCross"><h3>TrapCross</h3></div>'
        f'<div class="as-carte" data-url="/catalogue/beta/?t={QUERY_SECRET}" '
        'data-nom="TrapQuery"><h3>TrapQuery</h3>'
        '<span class="as-badge">Bogus</span></div>'
        f'<div class="as-carte" data-url="https://[::1/catalogue/x?t={QUERY_SECRET}" '
        'data-nom="TrapIpv6"><h3>TrapIpv6</h3></div>'
        f'<div class="as-carte" '
        f'data-url="https://user:{SECRET}@example.test/catalogue/ghost/?t={QUERY_SECRET}">'
        "</div>"
        "</body></html>"
    )

    def handler(request):
        return httpx.Response(200, text=page)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
            results = await AnimeSama("https://example.test/", client=client).search(
                "test"
            )

    assert [catalogue.name for catalogue in results] == ["Alpha"]
    assert "https://evil.test/catalogue/evil/" in caplog.text
    assert "https://example.test/catalogue/beta/" in caplog.text
    assert "https://example.test/catalogue/ghost/" in caplog.text
    assert_no_secret(caplog.text)


@pytest.mark.asyncio
async def test_seasons_log_redacts_invalid_links(caplog):
    page = (
        "<script>"
        f'panneauAnime("Piege query", "saison1?t={QUERY_SECRET}/vostfr");'
        f'panneauAnime("Piege absolu", '
        f'"https://user:{SECRET}@evil.test/saison9/vostfr");'
        'panneauAnime("Saison 2", "saison2/vf");'
        "</script>"
    )

    def handler(request):
        return httpx.Response(200, text=page)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/", name="Alpha", client=client
        )
        with caplog.at_level(logging.WARNING, logger="anime_sama_api.catalogue"):
            seasons = await catalogue.seasons()

    assert [season.name for season in seasons] == ["Saison 2"]
    assert "https://evil.test/saison9/" in caplog.text
    assert_no_secret(caplog.text)


def test_sync_resolution_failure_log_redacts_reference_query(caplog):
    episode = make_episode(
        {
            f"lien:123?j={QUERY_SECRET}": LinkError("absent"),
            "lien:124": "https://video.test/124",
        }
    )

    with caplog.at_level(logging.WARNING, logger="anime_sama_api.episode"):
        assert episode.best(["VOSTFR"]) == "https://video.test/124"

    assert "'lien:123'" in caplog.text
    assert QUERY_SECRET not in caplog.text


def test_downloader_retry_log_redacts_urls_in_exception_msg(
    monkeypatch, caplog, tmp_path
):
    class RetryableYoutubeDL:
        def __init__(self, params):
            self.params = params

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def download(self, urls):
            raise downloader_module.DownloadError(
                "HTTPError 503: Service Temporarily Unavailable for "
                f"https://user:{SECRET}@player.example/video?t={QUERY_SECRET} "
                f"(mirror //user:{SECRET}@cdn.example/video?t={QUERY_SECRET})"
            )

    monkeypatch.setattr(downloader_module, "YoutubeDL", RetryableYoutubeDL)
    monkeypatch.setattr(downloader_module.time, "sleep", lambda _delay: None)
    episode = Episode(
        Languages(vostfr=Players(["https://player.example/video"])),
        series_name="Fake Series",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )

    with caplog.at_level(logging.WARNING, logger="anime_sama_api.cli.downloader"):
        assert download(episode, tmp_path, max_retry_time=2) is False

    assert "HTTPError 503" in caplog.text
    assert "https://player.example/video" in caplog.text
    assert "//cdn.example/video" in caplog.text
    assert_no_secret(caplog.text)
