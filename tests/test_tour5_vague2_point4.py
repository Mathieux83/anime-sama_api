"""Tour 5 vague 2 point 4: JS HTML-like comments in the bdd script.

``<!--`` is a JavaScript single-line comment (Annex B HTML-like
comment): it runs to the end of the line and does not wait for a
closing ``-->``. The tokenizer only knew ``//`` and ``/* */``, so a
fake ``var eps1 = [...]`` after ``<!--`` stayed live code and, being
declared last, overwrote the real episode array. A ``<!--`` inside a
string, template literal or regex is data, not a comment, and must
not blank the rest of the line.
"""

import pytest

from anime_sama_api.link_resolver import parse_page


def _html(script: str) -> str:
    return f'<script data-source="bdd">{script}</script>'


def test_html_like_comment_fake_eps_does_not_overwrite_real() -> None:
    # The reported case: real eps1 first, then an unterminated
    # HTML-like comment carrying a fake eps1 (no "-->", no newline).
    data = parse_page(
        _html(
            'var eps1 = ["https://example.test/real"];\n'
            '<!-- var eps1 = ["https://evil.test/fake"];'
        )
    )
    assert data.players == {1: ["https://example.test/real"]}


@pytest.mark.parametrize("prefix", ["", " ", "\n", "; "])
def test_html_like_comment_blanks_to_end_of_line_only(prefix: str) -> None:
    # Everything after "<!--" on the line is comment (fake eps1 and
    # eps2 alike); declarations on the next line stay live.
    script = (
        'var eps1 = ["https://example.test/real"];'
        + prefix
        + '<!-- var eps1 = ["https://evil.test/fake"]; '
        + 'var eps2 = ["https://evil.test/fake2"];\n'
        + 'var eps2 = ["https://example.test/real2"];'
    )
    assert parse_page(_html(script)).players == {
        1: ["https://example.test/real"],
        2: ["https://example.test/real2"],
    }


def test_html_like_comment_fake_token_is_invisible() -> None:
    data = parse_page(
        _html(
            '<!-- var epsJeton = "FAKE";\n'
            'var eps1 = ["lien:11"]; var epsJeton = "REAL";'
        )
    )
    assert data.players == {1: ["lien:11"]}
    assert data.token == "REAL"


def test_html_like_comment_inside_eps_array() -> None:
    # Valid JS: the comment is blanked in the comment-free view too,
    # so the JSON array still decodes.
    data = parse_page(
        _html(
            'var eps1 = ["https://example.test/a", <!-- milieu\n'
            ' "https://example.test/b"];'
        )
    )
    assert data.players == {1: ["https://example.test/a", "https://example.test/b"]}


@pytest.mark.parametrize(
    "decoy",
    [
        'var x = "<!--"; ',
        "var x = '<!--'; ",
        "var x = `<!--`; ",
        "var x = /<!--/; ",
        'var x = "\\"<!--"; ',
    ],
)
def test_marker_inside_string_template_or_regex_is_preserved(
    decoy: str,
) -> None:
    # The marker is data here: the rest of the line (the real eps1
    # declaration) must not be blanked as a comment.
    script = decoy + 'var eps1 = ["https://example.test/real"];'
    assert parse_page(_html(script)).players == {1: ["https://example.test/real"]}


def test_marker_inside_episode_url_is_preserved() -> None:
    script = (
        'var eps1 = ["https://example.test/<!--"]; '
        'var eps2 = ["https://example.test/real2"];'
    )
    assert parse_page(_html(script)).players == {
        1: ["https://example.test/<!--"],
        2: ["https://example.test/real2"],
    }


def test_spaced_less_than_bang_decrement_is_not_a_comment() -> None:
    # Only the contiguous "<!--" opens a comment; "< !--" is the
    # comparison/negation/decrement operator sequence.
    script = 'var ok = 1 < !--x; var eps1 = ["https://example.test/real"];'
    assert parse_page(_html(script)).players == {1: ["https://example.test/real"]}
