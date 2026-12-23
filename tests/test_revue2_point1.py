"""Revue 2 point 1: yt-dlp logs and new_episodes warnings redact URLs.

The yt-dlp log filter only dropped a few known WARNING/ERROR lines;
every other INFO/WARNING/ERROR record from YoutubeDL.py reached the
log with the player URL intact (userinfo password and query token).
The new_episodes card warnings likewise printed raw page/image URLs.
"""

import logging
from datetime import datetime

import pytest

from anime_sama_api.cli.error_handling import ydl_log_filter
from anime_sama_api.top_level import AnimeSama

SECRET_URL = "https://user:s3cret@player.example:8443/video?token=abc123#frag"
SAFE_URL = "https://player.example:8443/video"
SECRETS = ("s3cret", "abc123", "user:")
SITE_URL = "https://example.test/"
FROZEN_NOW = datetime(2026, 12, 19, 18, 31)
VALID_IMAGE = "https://raw.githubusercontent.com/Anime-Sama/IMG/img/alpha.jpg"


def _ydl_record(level, msg, args=()):
    return logging.LogRecord(
        name="revue2.point1.ydl",
        level=level,
        pathname="yt_dlp/YoutubeDL.py",
        lineno=1,
        msg=msg,
        args=args,
        exc_info=None,
    )


def _emit(caplog, record):
    logger = logging.getLogger("revue2.point1.ydl")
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
    _emit(caplog, _ydl_record(level, f"Downloading {SECRET_URL} now"))

    assert len(caplog.records) == 1
    assert SAFE_URL in caplog.text
    _assert_no_secrets(caplog)


def test_ydl_log_filter_redacts_url_in_args(caplog):
    _emit(caplog, _ydl_record(logging.INFO, "Downloading %s now", (SECRET_URL,)))

    assert len(caplog.records) == 1
    assert SAFE_URL in caplog.text
    _assert_no_secrets(caplog)


@pytest.mark.parametrize(
    ("level", "msg"),
    [
        (
            logging.WARNING,
            f"Falling back on generic information extractor for {SECRET_URL}",
        ),
        (
            logging.WARNING,
            "Live HLS streams are not supported by the native downloader. "
            + SECRET_URL,
        ),
        (logging.ERROR, f"[Errno 61] Connection refused {SECRET_URL}"),
        (logging.ERROR, f"Unsupported URL: {SECRET_URL}"),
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
        f'<a class="as-carte-lien" href="{SECRET_URL}"></a></div>'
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
