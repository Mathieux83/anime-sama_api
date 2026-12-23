"""Revue 5 point 3: JS HTML-like close comment in the bdd script.

``-->`` at the start of a line (only whitespace or comments before it
on that line) is a JavaScript single-line comment (Annex B HTML-like
comment), the exact counterpart of the ``<!--`` opener fixed in
tour 5 vague 2 point 4. The tokenizer only knew ``//``, ``/* */`` and
``<!--``, so a fake ``var eps1 = [...]`` after a line-start ``-->``
stayed live code and, being declared last, overwrote the real episode
array. A ``-->`` inside a string, template literal or regex is data,
and ``a --> b`` mid-expression is the decrement/greater-than operator
pair: neither may blank the rest of the line.
"""

import pytest

from anime_sama_api.link_resolver import page_js_views, parse_page


def _html(script: str) -> str:
    return f'<script data-source="bdd">{script}</script>'


def test_close_comment_fake_eps_does_not_overwrite_real() -> None:
    # The reported case: real eps1 first, then a line-start "-->"
    # carrying a fake eps1 (no trailing newline).
    data = parse_page(
        _html(
            'var eps1 = ["https://example.test/real"];\n'
            '--> var eps1 = ["https://evil.test/fake"];'
        )
    )
    assert data.players == {1: ["https://example.test/real"]}


def test_close_comment_at_source_start() -> None:
    data = parse_page(
        _html(
            '--> var eps1 = ["https://evil.test/fake"];\n'
            'var eps1 = ["https://example.test/real"];'
        )
    )
    assert data.players == {1: ["https://example.test/real"]}


@pytest.mark.parametrize(
    "prefix",
    ["", " ", "   ", "\t", "/* c */ ", "/*c*/ /*d*/\t", "/* c\n c */ "],
)
def test_close_comment_blanks_to_end_of_line_only(prefix: str) -> None:
    # Only whitespace/comments precede "-->" on its line: everything
    # after it on the line is comment (fake eps1 and eps2 alike);
    # declarations on the next line stay live.
    script = (
        'var eps1 = ["https://example.test/real"];\n'
        + prefix
        + '--> var eps1 = ["https://evil.test/fake"]; '
        + 'var eps2 = ["https://evil.test/fake2"];\n'
        + 'var eps2 = ["https://example.test/real2"];'
    )
    assert parse_page(_html(script)).players == {
        1: ["https://example.test/real"],
        2: ["https://example.test/real2"],
    }


def test_close_comment_after_multiline_block_comment_tail() -> None:
    # Code precedes the block comment, but on the "-->" line itself
    # only the comment tail and whitespace come before it.
    data = parse_page(
        _html(
            'var eps1 = ["https://example.test/real"]; var x = 1; /*\n'
            '*/ --> var eps1 = ["https://evil.test/fake"];'
        )
    )
    assert data.players == {1: ["https://example.test/real"]}


def test_close_comment_fake_token_is_invisible() -> None:
    data = parse_page(
        _html(
            '--> var epsJeton = "FAKE";\nvar eps1 = ["lien:11"]; var epsJeton = "REAL";'
        )
    )
    assert data.players == {1: ["lien:11"]}
    assert data.token == "REAL"


@pytest.mark.parametrize(
    "decoy",
    [
        'var x = "-->"; ',
        "var x = '-->'; ",
        "var x = `-->`; ",
        "var x = /-->/; ",
        'var x = "\\"-->"; ',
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
        'var eps1 = ["https://example.test/-->"]; '
        'var eps2 = ["https://example.test/real2"];'
    )
    assert parse_page(_html(script)).players == {
        1: ["https://example.test/-->"],
        2: ["https://example.test/real2"],
    }


@pytest.mark.parametrize(
    "expr",
    [
        "var ok = a --> b; ",
        "var ok = a /* c */ --> b; ",
        "var ok = a-- > b; ",
        "var ok = a -- > b; ",
    ],
)
def test_decrement_greater_expression_is_not_a_comment(expr: str) -> None:
    # Mid-expression "-->" is "--" then ">", never a comment: the
    # real eps1 declaration after it on the line stays live.
    script = (
        "var a = 2; var b = 1; " + expr + 'var eps1 = ["https://example.test/real"];'
    )
    assert parse_page(_html(script)).players == {1: ["https://example.test/real"]}


def test_views_keep_offsets_and_blank_close_comment_in_both() -> None:
    page = _html(
        'var eps1 = ["https://example.test/real"];\n'
        '  --> var eps1 = ["https://evil.test/fake"];\n'
        'var eps2 = ["https://example.test/real2"];'
    )
    clean, masked = page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert [i for i, c in enumerate(clean) if c == "\n"] == [
        i for i, c in enumerate(page) if c == "\n"
    ]
    assert "evil" not in clean
    assert "evil" not in masked
    assert "https://example.test/real" in clean
    assert "https://example.test/real" not in masked
