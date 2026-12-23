"""Revue 5 point 2: ``redact_urls`` and ``www`` preceded by ``.``/``-``.

Tour 5 point 10 recognised a bare ``www.`` host only when the character
before ``www`` was not a word character, a dot or a hyphen, so valid
hostnames with ``www`` as a later label (``a.www.example.com``,
``see.www.example.com``, ``sub.www.example.com``) and a dash-prefixed
host (``-www.example.com``) kept their query token and fragment.

Contract decided here:

- ``www`` as a hostname label preceded by ``.`` (one or more labels
  before it) or by ``-`` is still a bare ``www`` host: userinfo, query
  and fragment are stripped, the written prefix (labels or dash), the
  host, port and path are preserved.
- Userinfo before such a host (``user@a.www...``, ``user@-www...``)
  is stripped whole, and so is a ``www`` host used as userinfo
  (``a.www.example@evil.example`` keeps only ``evil.example``).
- ``www`` glued to a word character (``xwww.example.com``,
  ``_www.example.com``) is not a ``www`` label: it is an ordinary
  word/host label, like any bare non-``www`` host, and stays
  untouched. Ordinary text, markdown and trailing punctuation are
  preserved, and long spaceless inputs stay linear.
"""

import pytest

from anime_sama_api import site_http

CASES = [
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


@pytest.mark.parametrize(("text", "expected"), CASES)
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
