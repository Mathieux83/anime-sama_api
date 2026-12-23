"""Tour 3 vague 2 point 9: residual userinfo redaction in _error_detail.

``_error_detail`` only stripped the query with a regex, so a transport
error embedding ``https://user:pass@host/...`` leaked the password.
It must go through the full URL redaction (userinfo, query and
fragment stripped), like ``_redact_urls``.

Assumed contract (documented, not over-promised): path segments are
kept as-is. A signed URL carrying its token in a path segment stays
visible in error messages, because a path segment cannot be told
apart from the diagnostic player path (episode id, file name) that
error messages exist to show.
"""

import httpx

from anime_sama_api import site_http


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
    assert site_http._safe_url(url) == (
        "https://player.example/fake-path-token-9/video.mp4"
    )
    detail = site_http._error_detail(httpx.ConnectError(f"failed {url}"))
    assert detail == "failed https://player.example/fake-path-token-9/video.mp4"
