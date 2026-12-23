"""Tour 5 vague 3 point 10: redact_urls forms without ``//``.

``redact_urls`` only recognised ``(https?:)?//...``, so a message
embedding ``https:host/path?token=...`` (scheme without slashes) or
``www.host/path?token=...`` (host without scheme) kept its query
token, fragment and any userinfo in logs. Both forms must go through
the same stripping as the ``//`` form (userinfo, query, fragment),
keeping the original shape, the path, trailing sentence punctuation
and ordinary text.
"""

import pytest

from anime_sama_api import site_http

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
