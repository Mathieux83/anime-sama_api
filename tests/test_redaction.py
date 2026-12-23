"""Redaction of secrets in URLs shown in errors and logs.

Userinfo, query strings and fragments must never leak through error
messages, log records or warnings, whatever the URL form (with or
without ``//``, bare ``www`` hosts, malformed hosts). Path segments are
kept by design: only userinfo, query and fragment are stripped.
"""

import json
import logging
from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from yt_dlp.utils import DownloadError

import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api import site_http, top_level
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli import config as config_module
from anime_sama_api.cli import internal_player
from anime_sama_api.cli.downloader import download
from anime_sama_api.cli.error_handling import ydl_log_filter
from anime_sama_api.episode import Episode, Languages, Players
from anime_sama_api.link_resolver import LinkError
from anime_sama_api.season import Season
from anime_sama_api.top_level import AnimeSama, find_site_url
from tests.helpers import make_config, make_episode, make_sleep_recorder

# ---------------------------------------------------------------------------
# URLs in errors/logs must never leak secrets.
# ---------------------------------------------------------------------------

SECRET_URL = "https://user:s3cret@player.example:8443/video?token=abc123#frag"
SAFE_URL = "https://player.example:8443/video"


def test_safe_url_strips_userinfo_query_and_fragment():
    assert site_http.safe_url(SECRET_URL) == SAFE_URL


def test_safe_url_keeps_valid_ipv6_host_and_port():
    url = "https://user:s3cret@[2001:db8::1]:8443/video?token=abc123#frag"
    assert site_http.safe_url(url) == "https://[2001:db8::1]:8443/video"


def test_safe_url_tolerates_malformed_ipv6_and_bad_port():
    assert site_http.safe_url("https://[::1/video?token=abc123") == "<invalid URL>"
    assert site_http.safe_url("https://player.example:99999/video") == "<invalid URL>"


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


# ---------------------------------------------------------------------------
# Yt-dlp logs and new_episodes warnings redact URLs.
# ---------------------------------------------------------------------------

SECRET_URL_YDL_CARDS = "https://user:s3cret@player.example:8443/video?token=abc123#frag"
SAFE_URL_YDL_CARDS = "https://player.example:8443/video"
SECRETS = ("s3cret", "abc123", "user:")
SITE_URL = "https://example.test/"
FROZEN_NOW = datetime(2026, 12, 19, 18, 31)
VALID_IMAGE = "https://raw.githubusercontent.com/Anime-Sama/IMG/img/alpha.jpg"


def _ydl_record(level, msg, args=()):
    return logging.LogRecord(
        name="redaction.ydl",
        level=level,
        pathname="yt_dlp/YoutubeDL.py",
        lineno=1,
        msg=msg,
        args=args,
        exc_info=None,
    )


def _emit(caplog, record):
    logger = logging.getLogger("redaction.ydl")
    logger.addFilter(ydl_log_filter)
    try:
        with caplog.at_level(logging.DEBUG, logger=logger.name):
            logger.handle(record)
    finally:
        logger.removeFilter(ydl_log_filter)


def _assert_no_secrets(caplog):
    for secret in SECRETS:
        assert secret not in caplog.text


@pytest.mark.parametrize("level", [logging.INFO, logging.WARNING, logging.ERROR])
def test_ydl_log_filter_redacts_url_at_info_warning_error(caplog, level):
    _emit(caplog, _ydl_record(level, f"Downloading {SECRET_URL_YDL_CARDS} now"))

    assert len(caplog.records) == 1
    assert SAFE_URL_YDL_CARDS in caplog.text
    _assert_no_secrets(caplog)


def test_ydl_log_filter_redacts_url_in_args(caplog):
    _emit(
        caplog, _ydl_record(logging.INFO, "Downloading %s now", (SECRET_URL_YDL_CARDS,))
    )

    assert len(caplog.records) == 1
    assert SAFE_URL_YDL_CARDS in caplog.text
    _assert_no_secrets(caplog)


@pytest.mark.parametrize(
    ("level", "msg"),
    [
        (
            logging.WARNING,
            f"Falling back on generic information extractor for {SECRET_URL_YDL_CARDS}",
        ),
        (
            logging.WARNING,
            "Live HLS streams are not supported by the native downloader. "
            + SECRET_URL_YDL_CARDS,
        ),
        (logging.ERROR, f"[Errno 61] Connection refused {SECRET_URL_YDL_CARDS}"),
        (logging.ERROR, f"Unsupported URL: {SECRET_URL_YDL_CARDS}"),
    ],
)
def test_ydl_log_filter_still_drops_known_lines(caplog, level, msg):
    _emit(caplog, _ydl_record(level, msg))

    assert caplog.records == []
    _assert_no_secrets(caplog)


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


def _parse(caplog, html):
    api = AnimeSama(SITE_URL)
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
        return list(api._yield_release_episodes_from(html, now=FROZEN_NOW))


def test_new_episodes_unreadable_card_warning_redacts_href(caplog):
    # Kept by the parser (name + data-url) but unreadable as a release:
    # no episode name, date or language. The warning must not fall back
    # to printing the raw href.
    html = (
        '<div class="as-carte" data-url="/catalogue/trap/" data-nom="Trap">'
        f'<a class="as-carte-lien" href="{SECRET_URL_YDL_CARDS}"></a></div>'
    )

    assert _parse(caplog, html) == []
    assert "skipping unreadable homepage card 'Trap'" in caplog.text
    _assert_no_secrets(caplog)


def test_new_episodes_invalid_card_warning_redacts_href(caplog):
    href = "https://[::1/catalogue?token=abc123"

    assert _parse(caplog, _card("Trap", href)) == []
    assert "skipping invalid homepage card" in caplog.text
    _assert_no_secrets(caplog)


def test_new_episodes_cross_origin_warning_redacts_page_url(caplog):
    href = "https://user:s3cret@evil.test/catalogue/evil/?token=abc123"

    assert _parse(caplog, _card("Trap", href)) == []
    assert "https://evil.test/catalogue/evil/" in caplog.text
    _assert_no_secrets(caplog)


def test_new_episodes_invalid_image_warning_redacts_image_url(caplog):
    image = "https://user:s3cret@cdn.test/alpha.jpg?token=abc123"
    html = _card("Trap", "/catalogue/trap/saison1/vostfr/", image=image)

    assert _parse(caplog, html) == []
    assert "https://cdn.test/alpha.jpg" in caplog.text
    _assert_no_secrets(caplog)


# ---------------------------------------------------------------------------
# URL redaction must cover every display path.
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Residual userinfo redaction in _error_detail.
# ---------------------------------------------------------------------------


def test_error_detail_redacts_userinfo_query_and_fragment():
    error = httpx.ConnectError(
        "failed https://user:fake-pass-9@player.example:8443/video"
        "?j=fake-query-9#fake-frag-9"
    )
    detail = site_http._error_detail(error)
    assert detail == "failed https://player.example:8443/video"
    assert "fake-pass-9" not in detail
    assert "fake-query-9" not in detail
    assert "fake-frag-9" not in detail
    assert "user:" not in detail


def test_error_detail_redacts_protocol_relative_url():
    error = httpx.ConnectError(
        "failed //user:fake-pass-9@player.example/video?j=fake-query-9"
    )
    detail = site_http._error_detail(error)
    assert "fake-pass-9" not in detail
    assert "fake-query-9" not in detail
    assert "user:" not in detail


def test_error_detail_keeps_plain_message_and_empty_fallback():
    assert site_http._error_detail(httpx.ConnectError("connection refused")) == (
        "connection refused"
    )
    assert site_http._error_detail(httpx.ReadTimeout("")) == "ReadTimeout"


def test_path_segments_are_kept_documented_contract():
    # Signed-URL token in a path segment: kept by design (see module
    # docstring and CHANGELOG), only userinfo/query/fragment go.
    url = "https://player.example/fake-path-token-9/video.mp4?j=fake-query-9"
    assert site_http.safe_url(url) == (
        "https://player.example/fake-path-token-9/video.mp4"
    )
    detail = site_http._error_detail(httpx.ConnectError(f"failed {url}"))
    assert detail == "failed https://player.example/fake-path-token-9/video.mp4"


# ---------------------------------------------------------------------------
# Redact_urls forms without ``//``.
# ---------------------------------------------------------------------------

CASES = [
    # Scheme without ``//`` (zero or one slash), query/fragment/userinfo.
    (
        "failed https:player.example/video?token=fake-token-10",
        "failed https:player.example/video",
    ),
    (
        "failed https:player.example:8443/video?token=fake#fake-frag",
        "failed https:player.example:8443/video",
    ),
    (
        "failed https:/player.example/video?token=fake-token-10",
        "failed https:/player.example/video",
    ),
    (
        "failed http:player.example/video#fake-frag",
        "failed http:player.example/video",
    ),
    (
        "failed https:user:fake-pass-10@player.example/video?token=fake",
        "failed https:player.example/video",
    ),
    (
        "failed https:/user:fake-pass-10@player.example:8443/video#fake",
        "failed https:/player.example:8443/video",
    ),
    (
        "failed HTTPS:PLAYER.example/Video?token=fake-token-10",
        "failed HTTPS:PLAYER.example/Video",
    ),
    (
        "failed https:[::1]:8443/video?token=fake-token-10",
        "failed https:[::1]:8443/video",
    ),
    (
        "failed https:///user:fake-pass-10@player.example/video?token=fake",
        "failed https:///player.example/video",
    ),
    # ``www.`` host without scheme.
    (
        "failed www.player.example/video?token=fake-token-10",
        "failed www.player.example/video",
    ),
    (
        "failed www.player.example:8443/video?token=fake#fake-frag",
        "failed www.player.example:8443/video",
    ),
    (
        "failed www.player.example?token=fake-token-10",
        "failed www.player.example",
    ),
    (
        "failed WWW.PLAYER.example/Video?token=fake-token-10",
        "failed WWW.PLAYER.example/Video",
    ),
    (
        "failed www.example@evil.example/video?token=fake-token-10",
        "failed evil.example/video",
    ),
    # Existing ``//`` forms keep their exact behaviour.
    (
        "failed https://user:fake-pass-10@player.example:8443/video?token=fake",
        "failed https://player.example:8443/video",
    ),
    (
        "failed //user:fake-pass-10@player.example/video?token=fake",
        "failed //player.example/video",
    ),
    # Trailing sentence punctuation and enclosing brackets stay outside.
    (
        "Échec (https:player.example/video?token=fake-token-10).",
        "Échec (https:player.example/video).",
    ),
    (
        "[voir www.player.example/video?token=fake-token-10]!",
        "[voir www.player.example/video]!",
    ),
    (
        "{https:/player.example/video?token=fake-token-10};",
        "{https:/player.example/video};",
    ),
    (
        "[lien](www.player.example/video?token=fake-token-10)",
        "[lien](www.player.example/video)",
    ),
    (
        "voir www.player.example/video?token=fake-token-10, puis la suite",
        "voir www.player.example/video, puis la suite",
    ),
    (
        "voir https:player.example/video?token=fake-token-10.",
        "voir https:player.example/video.",
    ),
    (
        "`www.player.example/video?token=fake-token-10`",
        "`www.player.example/video`",
    ),
    (
        "|www.player.example/video?token=fake-token-10|",
        "|www.player.example/video|",
    ),
    # No secret: the URL shape is preserved as written.
    ("voir https:player.example/video", "voir https:player.example/video"),
    ("voir www.player.example/video", "voir www.player.example/video"),
    ("voir https://player.example/video", "voir https://player.example/video"),
    # Ordinary text is not a URL and stays untouched.
    (
        "Note https: voir le site www. puis version 1.2.3, ratio 12:30.",
        "Note https: voir le site www. puis version 1.2.3, ratio 12:30.",
    ),
    (
        "Le mot www.example reste, et https:exemple aussi.",
        "Le mot www.example reste, et https:exemple aussi.",
    ),
    ("connection refused", "connection refused"),
]


@pytest.mark.parametrize(("text", "expected"), CASES)
def test_redact_urls_without_double_slash(text, expected):
    result = site_http.redact_urls(text)
    assert result == expected
    assert "fake" not in result


def test_redact_urls_long_trapped_input():
    # Long spaceless tokens must stay linear: no catastrophic regex
    # backtracking on a dotted host, a bare label or plain text.
    dotted = "www." + "a." * 20000 + "example/video?token=fake-token-10"
    assert site_http.redact_urls(dotted) == dotted.split("?")[0]
    bare = "https:" + "a" * 50000 + "?token=fake-token-10"
    assert site_http.redact_urls(bare) == bare.split("?")[0]
    plain = "a" * 100000
    assert site_http.redact_urls(plain) == plain
    www_bare = "www." + "a" * 50000
    assert site_http.redact_urls(www_bare) == www_bare
    punct = "www.player.example/video?token=fake-token-10" + "!" * 20000
    assert site_http.redact_urls(punct) == "www.player.example/video" + "!" * 20000
    slashes = "https:" + "/" * 50000 + "player.example/video?token=fake"
    assert site_http.redact_urls(slashes) == slashes.split("?")[0]


# ---------------------------------------------------------------------------
# ``redact_urls`` and ``www`` preceded by ``.``/``-``.
# ---------------------------------------------------------------------------

CASES_WWW_PREFIXED = [
    # The three reported forms: query token stripped, prefix kept.
    (
        "failed a.www.example.com/p?token=fake-token-2",
        "failed a.www.example.com/p",
    ),
    (
        "failed see.www.example.com/p?token=fake-token-2",
        "failed see.www.example.com/p",
    ),
    (
        "failed -www.example.com/p?token=fake-token-2",
        "failed -www.example.com/p",
    ),
    # Fragment, several labels before www, port, uppercase.
    (
        "failed sub.www.example.com/p#fake-frag-2",
        "failed sub.www.example.com/p",
    ),
    (
        "failed a.b.www.example.com:8443/p?token=fake-token-2#fake-frag-2",
        "failed a.b.www.example.com:8443/p",
    ),
    (
        "failed -www.example.com/p#fake-frag-2",
        "failed -www.example.com/p",
    ),
    (
        "failed A.WWW.EXAMPLE.COM/P?token=fake-token-2",
        "failed A.WWW.EXAMPLE.COM/P",
    ),
    # No path: query/fragment directly after the host.
    (
        "failed a.www.example.com?token=fake-token-2",
        "failed a.www.example.com",
    ),
    (
        "failed -www.example.com#fake-frag-2",
        "failed -www.example.com",
    ),
    # Fragment before query: both go, whichever mark comes first.
    (
        "failed a.www.example.com/p#fake-frag-2?token=fake-token-2",
        "failed a.www.example.com/p",
    ),
    # Userinfo before such a host is stripped whole.
    (
        "failed fake-user:fake-pass-2@a.www.example.com/p?token=fake-token-2",
        "failed a.www.example.com/p",
    ),
    (
        "failed fake-user@-www.example.com/p?token=fake-token-2",
        "failed -www.example.com/p",
    ),
    # A www host used as userinfo is stripped whole, dash kept outside.
    (
        "failed a.www.example.com@evil.example/p?token=fake-token-2",
        "failed evil.example/p",
    ),
    (
        "failed -www.example.com@evil.example/p?token=fake-token-2#fake-frag-2",
        "failed -evil.example/p",
    ),
    # Scheme forms with a www host keep their written shape.
    (
        "failed https:www.example.com/p#fake-frag-2",
        "failed https:www.example.com/p",
    ),
    (
        "failed https:/www.example.com/p?token=fake-token-2",
        "failed https:/www.example.com/p",
    ),
    (
        "failed https:///www.example.com/p?token=fake-token-2",
        "failed https:///www.example.com/p",
    ),
    (
        "failed https:/a.www.example.com/p?token=fake-token-2",
        "failed https:/a.www.example.com/p",
    ),
    # Markdown and trailing sentence punctuation stay outside.
    (
        "[lien](a.www.example.com/p?token=fake-token-2)",
        "[lien](a.www.example.com/p)",
    ),
    (
        "(see.www.example.com/p?token=fake-token-2).",
        "(see.www.example.com/p).",
    ),
    (
        "voir -www.example.com/p?token=fake-token-2, puis la suite",
        "voir -www.example.com/p, puis la suite",
    ),
    # No secret: the written shape is preserved.
    (
        "voir a.www.example.com/p puis -www.example.com/p.",
        "voir a.www.example.com/p puis -www.example.com/p.",
    ),
]

GUARDS = [
    # www glued to a word character is not a www label: untouched,
    # like any bare non-www host or ordinary word.
    "failed xwww.example.com/p?token=fake-token-2",
    "failed _www.example.com/p?token=fake-token-2",
    "Le mot xwww.example reste, version 1.2.3, ratio 12:30.",
    "Note https: voir le site www. puis a.www. et -www. ici.",
    "connection refused",
]


@pytest.mark.parametrize(("text", "expected"), CASES_WWW_PREFIXED)
def test_redact_urls_www_preceded_by_dot_or_dash(text, expected):
    result = site_http.redact_urls(text)
    assert result == expected
    assert "fake" not in result


@pytest.mark.parametrize("text", GUARDS)
def test_redact_urls_ordinary_text_untouched(text):
    assert site_http.redact_urls(text) == text


def test_redact_urls_long_prefixed_inputs():
    # Long spaceless tokens must stay linear: many labels before www,
    # a long userinfo, dotted plain text with no www at all.
    labelled = "a." * 20000 + "www.example.com/p?token=fake-token-2"
    assert site_http.redact_urls(labelled) == labelled.split("?")[0]
    userinfo = "u" * 50000 + "@a.www.example.com/p?token=fake-token-2"
    assert site_http.redact_urls(userinfo) == "a.www.example.com/p"
    dotted = "a." * 20000 + "example"
    assert site_http.redact_urls(dotted) == dotted
    dashed = "-www." + "a." * 20000 + "example/p?token=fake-token-2"
    assert site_http.redact_urls(dashed) == dashed.split("?")[0]
