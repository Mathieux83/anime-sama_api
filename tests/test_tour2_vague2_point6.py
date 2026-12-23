"""Tour 2 vague 2 point 6: fake eps declarations inside JS strings.

parse_page searched epsJeton/epsN over the whole bdd source, so a
declaration-shaped motif inside a quoted string (ad, config) was taken
for the real token, or rejected an otherwise valid page. Comments were
already stripped quote-aware; strings were not. Declarations are now
located on a masked view (string/comment/regex contents blanked,
offsets preserved) and values read from the comment-free source.
"""

import pytest

from anime_sama_api.link_resolver import LinkError, parse_page


def _html(script: str) -> str:
    return f'<script data-source="bdd">{script}</script>'


def test_fake_token_in_string_is_ignored() -> None:
    data = parse_page(
        _html(
            'var x=\', epsJeton = "FAKE"\';var eps1=["lien:11"]; var epsJeton="REAL";'
        )
    )
    assert data.token == "REAL"
    assert data.players == {1: ["lien:11"]}


def test_fake_eps_array_in_string_is_ignored() -> None:
    data = parse_page(
        _html('var x=\'var eps99=["lien:99"]\';var eps1=["https://example.test/v"];')
    )
    assert data.players == {1: ["https://example.test/v"]}


def test_fake_eps_array_in_string_does_not_overwrite_real() -> None:
    data = parse_page(
        _html(
            'var eps1=["https://example.test/real"];'
            "var x='var eps1=[\"https://example.test/fake\"]';"
        )
    )
    assert data.players == {1: ["https://example.test/real"]}


@pytest.mark.parametrize(
    "decoy",
    [
        'var a="var eps2=[\\"lien:22\\"], epsJeton=\\"FAKE\\"";',
        'var b=`var eps3=["lien:33"], epsJeton="FAKE"`;',
        'var c=\'it\\\'s , epsJeton="FAKE", eps4=["lien:44"]\';',
        'var d="/* var eps5=[\\"lien:55\\"] */";',
        "var e='// var eps6=[\"lien:66\"]';",
        '/* var eps7=["lien:77"], epsJeton="FAKE" */',
        '// var eps8=["lien:88"], epsJeton="FAKE"\n',
        'var r=/var eps9=\\["lien:99"\\], epsJeton="FAKE"/;',
    ],
)
def test_decoys_in_strings_comments_and_regex_are_ignored(decoy: str) -> None:
    data = parse_page(_html(decoy + 'var eps1=["lien:11"]; var epsJeton="REAL";'))
    assert data.token == "REAL"
    assert data.players == {1: ["lien:11"]}


def test_fake_final_order_in_string_is_ignored() -> None:
    data = parse_page(
        _html("var x='epsOrdreFinal = true';var eps1=[\"https://example.test/v\"];")
    )
    assert data.final_order is False


def test_real_final_order_still_detected_after_decoy() -> None:
    data = parse_page(
        _html(
            "var x='epsOrdreFinal = false';"
            'var eps1=["https://example.test/v"]; var epsOrdreFinal=true;'
        )
    )
    assert data.final_order is True


def test_fake_token_inside_eps_url_is_ignored() -> None:
    data = parse_page(
        _html(
            'var eps1=["https://example.test/v?q=, epsJeton=\\"FAKE\\""];'
            'var epsJeton="REAL";'
        )
    )
    assert data.token == "REAL"
    assert data.players == {1: ['https://example.test/v?q=, epsJeton="FAKE"']}


def test_only_fake_token_still_raises_missing() -> None:
    with pytest.raises(LinkError, match="epsJeton missing"):
        parse_page(_html('var x=\', epsJeton = "FAKE"\';var eps1=["lien:11"];'))


def test_only_fake_eps_array_still_raises() -> None:
    with pytest.raises(LinkError, match="No inline epsN"):
        parse_page(_html("var x='var eps99=[\"lien:99\"]';"))


def test_regex_literal_with_quote_does_not_hide_declarations() -> None:
    data = parse_page(
        _html(
            "var r=/\"/; var s=/'/; var t=/`/;"
            'var eps1=["lien:11"]; var epsJeton="REAL";'
        )
    )
    assert data.token == "REAL"
    assert data.players == {1: ["lien:11"]}


def test_division_does_not_hide_declarations() -> None:
    data = parse_page(
        _html('var x=10/2; var y=x/5;var eps1=["lien:11"]; var epsJeton="REAL";')
    )
    assert data.token == "REAL"
    assert data.players == {1: ["lien:11"]}


def test_template_interpolation_decoy_is_ignored() -> None:
    data = parse_page(
        _html(
            'var x=`a${\'var eps99=["lien:99"]\'}b, epsJeton="FAKE"`;'
            'var eps1=["lien:11"]; var epsJeton="REAL";'
        )
    )
    assert data.token == "REAL"
    assert data.players == {1: ["lien:11"]}
