"""HTML/JS parsing: fake scripts, comments and quoted strings.

Only real script contents are JavaScript: fake markers hidden in HTML or
JS comments, quoted strings, template literals, regexes, tag attributes
and inert or foreign contexts must stay invisible, while quoted names and
separators inside real code must survive parsing untouched.
"""

import json
import time
from pathlib import Path

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli import config as config_module
from anime_sama_api.link_resolver import LinkError, page_js_views, parse_page
from anime_sama_api.season import EpisodeDataUnavailableError, Season, SeasonLangPage
from anime_sama_api.utils import remove_some_js_comments
from tests.helpers import _names, _seasons

# JS comments/comma declarations and template fields.


def _html(script: str) -> str:
    return f'<script data-source="bdd">{script}</script>'


@pytest.mark.parametrize(
    "script",
    [
        'var eps1 = ["https://example.test/v"] /* lecteur principal */;',
        'var eps1 = ["https://example.test/v"] // lecteur principal\n',
        'var eps1 = ["https://example.test/v"]; /* var eps1 = ["evil"]; */',
        (
            'var eps1 = /* avant */ ["https://example.test/v", // milieu\n'
            ' "https://example.test/w"];'
        ),
    ],
)
def test_eps_array_with_js_comment(script: str) -> None:
    players = parse_page(_html(script)).players
    assert players[1][0] == "https://example.test/v"
    assert all("evil" not in url for urls in players.values() for url in urls)


@pytest.mark.parametrize(
    "script",
    [
        'var eps1 = ["https://example.test/v"], eps2 = ["https://example.test/w"];',
        'let eps1 = ["https://example.test/v"],\n eps2 = ["https://example.test/w"];',
        (
            'const eps1 = ["https://example.test/v"] /* c */,'
            ' eps2 = ["https://example.test/w"];'
        ),
    ],
)
def test_eps_comma_declaration(script: str) -> None:
    assert parse_page(_html(script)).players == {
        1: ["https://example.test/v"],
        2: ["https://example.test/w"],
    }


def test_eps_comma_declaration_with_jeton() -> None:
    data = parse_page(_html('var eps1 = ["lien:11"], epsJeton = "tok";'))
    assert data.players == {1: ["lien:11"]}
    assert data.token == "tok"


@pytest.mark.parametrize(
    "script",
    [
        'var eps1 = ["https://example.test/v"] /* c */.concat(["x"]);',
        'var eps1 = ["https://example.test/v"] /* jamais ferme;',
        'var eps1 = ["https://example.test/v"], eps2 = ["x"].concat(["y"]);',
    ],
)
def test_eps_unsupported_syntax_still_raises(script: str) -> None:
    with pytest.raises(LinkError):
        parse_page(_html(script))


def _write_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, episode_path: str
) -> None:
    system_dir = tmp_path / "system-config"
    system_dir.mkdir(parents=True, exist_ok=True)
    (system_dir / "config.toml").write_bytes(
        f"episode_path = {json.dumps(episode_path)}\n".encode()
    )
    monkeypatch.setattr(
        config_module, "user_config_dir", lambda *args, **kwargs: str(system_dir)
    )
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize(
    "episode_path",
    [
        "{series.__class__}/{episode}",
        "{series[0]}/{episode}",
        "{season.__class__.__mro__}/{episode}",
        "{episode[0]}",
        "{series}/{episode.__len__}",
    ],
)
def test_config_rejects_attribute_or_index_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, episode_path: str
) -> None:
    _write_config(tmp_path, monkeypatch, episode_path)

    with pytest.raises(config_module.ConfigError, match=r"episode_path"):
        config_module.load_config()


# _SCRIPT_RE quadratic on unterminated openings.

LIMIT_S = 1.0


def test_only_script_contents_are_js_and_fakes_stay_masked():
    page = (
        "<p>panneauAnime('page fake')</p>"
        "<script>var a = 'x'; // comment fake\nvar b = `tpl fake`;</script>"
        "tail"
    )
    clean, masked = page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert "panneauAnime" not in clean
    assert "comment fake" not in clean
    assert "tail" not in clean
    assert "'x'" in clean
    assert "'x'" not in masked
    assert "tpl fake" in clean
    assert "tpl fake" not in masked


def test_script_span_semantics_preserved():
    # Unterminated script: content reads to end of file.
    clean, _ = page_js_views("<script>var a = 1;")
    assert clean.strip() == "var a = 1;"
    # Opening tag with no ">": no content at all.
    clean, _ = page_js_views("<script var a = 1;")
    assert clean.strip() == ""
    # <scriptx> is not a script opening.
    clean, _ = page_js_views("<scriptx>var a = 1;</scriptx>")
    assert clean.strip() == ""
    # Case-insensitive tags, attributes, space before closing ">".
    clean, _ = page_js_views("<SCRIPT type='x'>var a = 1;</SCRIPT >")
    assert clean.strip() == "var a = 1;"
    # First closing tag wins; text between scripts is not JS.
    clean, _ = page_js_views(
        "<script>var a = 1;</script>var b = 2;<script>var c = 3;</script>"
    )
    assert "var a" in clean
    assert "var b" not in clean
    assert "var c" in clean
    # "</script foo>" closes the script (end tag with attributes,
    # tour 5 vague 2 point 3): following page text is not JS.
    clean, _ = page_js_views("<script>var a = 1;</script foo>var b = 2;</script>")
    assert "var a" in clean
    assert "var b" not in clean


def test_unterminated_script_openings_are_linear():
    # 160 KiB of "<script " with no ">" anywhere: the old regex
    # rescanned to EOF per occurrence (~2.5 s here, O(n^2)).
    page = "<script " * 20_480
    start = time.perf_counter()
    clean, masked = page_js_views(page)
    elapsed = time.perf_counter() - start
    assert clean.strip() == ""
    assert masked.strip() == ""
    assert elapsed < LIMIT_S


# JS HTML-like close comment in the bdd script.


def _html_close_comment(script: str) -> str:
    return f'<script data-source="bdd">{script}</script>'


def test_close_comment_fake_eps_does_not_overwrite_real() -> None:
    # The reported case: real eps1 first, then a line-start "-->"
    # carrying a fake eps1 (no trailing newline).
    data = parse_page(
        _html_close_comment(
            'var eps1 = ["https://example.test/real"];\n'
            '--> var eps1 = ["https://evil.test/fake"];'
        )
    )
    assert data.players == {1: ["https://example.test/real"]}


def test_close_comment_at_source_start() -> None:
    data = parse_page(
        _html_close_comment(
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
    assert parse_page(_html_close_comment(script)).players == {
        1: ["https://example.test/real"],
        2: ["https://example.test/real2"],
    }


def test_close_comment_after_multiline_block_comment_tail() -> None:
    # Code precedes the block comment, but on the "-->" line itself
    # only the comment tail and whitespace come before it.
    data = parse_page(
        _html_close_comment(
            'var eps1 = ["https://example.test/real"]; var x = 1; /*\n'
            '*/ --> var eps1 = ["https://evil.test/fake"];'
        )
    )
    assert data.players == {1: ["https://example.test/real"]}


def test_close_comment_fake_token_is_invisible() -> None:
    data = parse_page(
        _html_close_comment(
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
    assert parse_page(_html_close_comment(script)).players == {
        1: ["https://example.test/real"]
    }


def test_marker_inside_episode_url_is_preserved() -> None:
    script = (
        'var eps1 = ["https://example.test/-->"]; '
        'var eps2 = ["https://example.test/real2"];'
    )
    assert parse_page(_html_close_comment(script)).players == {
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
    assert parse_page(_html_close_comment(script)).players == {
        1: ["https://example.test/real"]
    }


def test_views_keep_offsets_and_blank_close_comment_in_both() -> None:
    page = _html_close_comment(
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


# Inert / foreign / double-escaped fake scripts.

FAKE = 'panneauAnime("Fake", "saison9/vostfr");'
REAL = 'panneauAnime("Saison 1", "saison1/vostfr");'
REAL_SCRIPT = f"<script>{REAL}</script>"
FAKE_SCRIPT = f"<script>{FAKE}</script>"
LIMIT_S_INERT_CONTEXTS = 1.0


def _assert_only_real(page: str) -> None:
    clean, masked = page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert "Fake" not in clean
    assert masked.count("panneauAnime") == 1
    assert REAL in clean
    # Offsets are page coordinates in both views.
    assert clean.index(REAL) == page.index(REAL)
    assert masked.index("panneauAnime") == page.index(REAL)


@pytest.mark.parametrize(
    "page",
    [
        # Template content is inert; nested templates nest.
        f"<template>{FAKE_SCRIPT}</template>{REAL_SCRIPT}",
        f"<TEMPLATE>{FAKE_SCRIPT}</TEMPLATE>{REAL_SCRIPT}",
        (
            f"<template><template>{FAKE_SCRIPT}</template>"
            f"{FAKE_SCRIPT}</template>{REAL_SCRIPT}"
        ),
        (
            f"<template><template><template>{FAKE_SCRIPT}</template>"
            f"</template>{FAKE_SCRIPT}</template>{REAL_SCRIPT}"
        ),
        # The self-closing flag is ignored on an HTML template.
        f"<template/>{FAKE_SCRIPT}</template>{REAL_SCRIPT}",
        f"<template />{FAKE_SCRIPT}</template>{REAL_SCRIPT}",
        # A fake </template> inside raw text, a comment, an
        # attribute or an inert script does not close the template.
        (
            f"<template><textarea></template></textarea>"
            f"{FAKE_SCRIPT}</template>{REAL_SCRIPT}"
        ),
        f"<template><style></template></style>{FAKE_SCRIPT}</template>{REAL_SCRIPT}",
        f"<template><!-- </template> -->{FAKE_SCRIPT}</template>{REAL_SCRIPT}",
        (
            f'<template><div title="</template>">{FAKE_SCRIPT}</div>'
            f"</template>{REAL_SCRIPT}"
        ),
        (
            f'<template><script>var s = "</template>";{FAKE}</script>'
            f"</template>{REAL_SCRIPT}"
        ),
        # Foreign content inside a template stays inert, and its
        # self-closing script does not swallow what follows.
        f"<template><svg><script>{FAKE}</script></svg></template>{REAL_SCRIPT}",
        f"<template><svg><script/></svg>{FAKE_SCRIPT}</template>{REAL_SCRIPT}",
        (
            f"<template><svg><![CDATA[</template>]]></svg>"
            f"{FAKE_SCRIPT}</template>{REAL_SCRIPT}"
        ),
        # Double-escaped inert script: the </template> between the
        # two </script> is script text, not a template end tag.
        (
            f"<template><script><!--<script></script></template>\n-->"
            f"</script>{FAKE_SCRIPT}</template>{REAL_SCRIPT}"
        ),
        # Unterminated template: the rest is inert.
        f"<template>{FAKE_SCRIPT}",
        f"<template><template>{FAKE_SCRIPT}</template>",
        # Lookalike names are ordinary elements: their children
        # are scanned (real script preserved, see guard below),
        # and a stray </template> closes nothing.
        f"</template>{REAL_SCRIPT}",
    ],
)
def test_template_scripts_are_inert(page):
    if REAL not in page:
        clean, masked = page_js_views(page)
        assert len(clean) == len(masked) == len(page)
        assert "panneauAnime" not in clean
        assert "panneauAnime" not in masked
    else:
        _assert_only_real(page)


@pytest.mark.parametrize(
    "page",
    [
        f"<template-foo>{REAL_SCRIPT}</template-foo>",
        f"<templatex>{REAL_SCRIPT}</templatex>",
        f"<noscript-foo>{REAL_SCRIPT}</noscript-foo>",
        f"<svg-foo><script/>{REAL}</script></svg-foo>",
        f"<math-foo><script/>{REAL}</script></math-foo>",
    ],
)
def test_lookalike_context_elements_do_not_hide_real_scripts(page):
    _assert_only_real(page)


@pytest.mark.parametrize(
    "page",
    [
        # Noscript is raw text while scripting is enabled.
        f"<noscript>{FAKE_SCRIPT}</noscript>{REAL_SCRIPT}",
        f"<NOSCRIPT>{FAKE_SCRIPT}</NOSCRIPT>{REAL_SCRIPT}",
        f"<noscript/>{FAKE_SCRIPT}</noscript>{REAL_SCRIPT}",
        f"<noscript><script>/*</noscript>{REAL_SCRIPT}",
        # Lookalike end tags do not end the raw text.
        f"<noscript></noscript-foo>{FAKE_SCRIPT}</noscript>{REAL_SCRIPT}",
        f"<noscript></noscript.foo>{FAKE_SCRIPT}</noscript >{REAL_SCRIPT}",
        # The first conforming end tag ends it: a nested opening
        # is text, so the script after it is real.
        f"<noscript><noscript></noscript>{REAL_SCRIPT}</noscript>",
        # Unterminated noscript: the rest is text.
        f"<noscript>{FAKE_SCRIPT}",
    ],
)
def test_noscript_scripts_are_inert(page):
    if REAL not in page:
        clean, masked = page_js_views(page)
        assert len(clean) == len(masked) == len(page)
        assert "panneauAnime" not in clean
    else:
        _assert_only_real(page)


@pytest.mark.parametrize(
    "page",
    [
        # Self-closing foreign scripts are empty elements: they
        # must not swallow the real script after them.
        f"<svg><script/></svg>{REAL_SCRIPT}",
        f"<svg><script /></svg>{REAL_SCRIPT}",
        f'<svg><script foo="bar"/></svg>{REAL_SCRIPT}',
        f"<svg><script foo='bar' /></svg>{REAL_SCRIPT}",
        f"<math><script/></math>{REAL_SCRIPT}",
        f"<math><script /></math>{REAL_SCRIPT}",
        f"<svg><g><script/></g></svg>{REAL_SCRIPT}",
        f"<svg><svg><script/></svg></svg>{REAL_SCRIPT}",
        f"<svg><script/>{FAKE}</svg>{REAL_SCRIPT}",
        # Self-closing svg/math roots open no foreign content:
        # the following script is HTML (flag ignored).
        f"<svg/><script/>{REAL}</script>",
        f"<math/><script/>{REAL}</script>",
        # A MathML script does not execute.
        f"<math><script>{FAKE}</script></math>{REAL_SCRIPT}",
        (
            f"<math><annotation-xml><script>{FAKE}</script>"
            f"</annotation-xml></math>{REAL_SCRIPT}"
        ),
        (
            f'<math><annotation-xml encoding="text/plain">'
            f"<script>{FAKE}</script></annotation-xml></math>"
            f"{REAL_SCRIPT}"
        ),
        # CDATA in foreign content is text, not markup.
        f"<svg><![CDATA[</svg>{FAKE_SCRIPT}]]></svg>{REAL_SCRIPT}",
        f"<math><![CDATA[{FAKE_SCRIPT}]]></math>{REAL_SCRIPT}",
        # In HTML, <![CDATA[ is a bogus comment: no script either.
        f"<![CDATA[{FAKE_SCRIPT}]]>{REAL_SCRIPT}",
        # Breakout end tag leaves foreign content.
        f"<svg></p>{REAL_SCRIPT}",
        # A font without color/face/size stays foreign.
        f"<svg><font><script/></font></svg>{REAL_SCRIPT}",
    ],
)
def test_foreign_self_closing_and_math_scripts(page):
    _assert_only_real(page)


@pytest.mark.parametrize(
    "page",
    [
        # A non-self-closing SVG script executes and counts.
        f"<svg><script>{REAL}</script></svg>",
        f"<svg><g><script>{REAL}</script></g></svg>",
        f"<math><svg><script>{REAL}</script></svg></math>",
        # Raw-text names are ordinary foreign elements in SVG:
        # a script inside them still executes.
        f"<svg><textarea><script>{REAL}</script></textarea></svg>",
        f"<svg><style><script>{REAL}</script></style></svg>",
        f"<svg><noscript><script>{REAL}</script></noscript></svg>",
        f"<svg><template><script>{REAL}</script></template></svg>",
        # HTML integration points: HTML rules (and scripts) again.
        f"<svg><foreignObject>{REAL_SCRIPT}</foreignObject></svg>",
        f"<svg><foreignObject><script/>{REAL}</script></foreignObject></svg>",
        f"<svg><desc>{REAL_SCRIPT}</desc></svg>",
        f"<svg><title>{REAL_SCRIPT}</title></svg>",
        f"<math><mtext>{REAL_SCRIPT}</mtext></math>",
        f"<math><mi><script/>{REAL}</script></mi></math>",
        (
            f'<math><annotation-xml encoding="text/html">'
            f"{REAL_SCRIPT}</annotation-xml></math>"
        ),
        (
            f"<math><annotation-xml encoding='application/xhtml+xml'>"
            f"<script/>{REAL}</script></annotation-xml></math>"
        ),
        # Breakout start tags leave foreign content.
        f"<svg><div><script/>{REAL}</script></div></svg>",
        f"<math><p>{REAL_SCRIPT}",
        f'<svg><font color="red"><script/>{REAL}</script></svg>',
        # CDATA / comments inside an SVG script are not its end tag.
        f'<svg><script><![CDATA[var s = "</script>";]]>\n{REAL}</script></svg>',
        f"<svg><script><![CDATA[{REAL}]]></script></svg>",
        f"<svg><script><!--</script>-->\n{REAL}\n</script></svg>",
        f"<svg><script><!--{FAKE}-->\n{REAL}\n</script></svg>",
        f"<svg><script><script/></script></svg>{REAL_SCRIPT}",
        # Closing the foreign root restores HTML context.
        f"<svg><script/></svg><script/>{REAL}</script>",
        f"<svg><foreignObject></svg><script/>{REAL}</script>",
    ],
)
def test_executable_foreign_and_integration_scripts_count(page):
    _assert_only_real(page)


@pytest.mark.parametrize(
    "page",
    [
        # Not self-closing: an unquoted value swallows the
        # solidus, and "/ >" is not a self-closing flag either.
        f"<svg><script foo=bar/>{FAKE}</script></svg>{REAL_SCRIPT}",
        f"<svg><script / >{FAKE}</script></svg>{REAL_SCRIPT}",
    ],
)
def test_foreign_script_without_self_closing_flag_counts(page):
    clean, masked = page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert FAKE in clean
    assert REAL in clean
    assert masked.count("panneauAnime") == 2


@pytest.mark.parametrize(
    "page",
    [
        # Double-escaped: the first </script> only unwinds to
        # the escaped state, REAL is still script text.
        f"<script><!--<script></script>\n{REAL}\n</script>{FAKE}",
        f"<script><!--<SCRIPT></SCRIPT>\n{REAL}\n</script>{FAKE}",
        f"<script><!--<script/></script>\n{REAL}\n</script>{FAKE}",
        f"<script><!--<script ></script>\n{REAL}\n</script>{FAKE}",
        f"<script><!-- <script> </script>\n{REAL}\n--></script>{FAKE}",
        # A second nested <script> does not nest further.
        f"<script><!--<script><script></script>\n{REAL}\n</script>{FAKE}",
        # <!--!> is not an abrupt close inside script data.
        f"<script><!--!><script></script>\n{REAL}\n</script>{FAKE}",
    ],
)
def test_double_escaped_script_keeps_real_call(page):
    _assert_only_real(page)


@pytest.mark.parametrize(
    "page",
    [
        # Single-escaped: </script> closes the script.
        f"<script><!--</script>{FAKE}{REAL_SCRIPT}",
        # --> leaves the escaped state; </script> then closes.
        f"<script><!-- --></script>{FAKE}{REAL_SCRIPT}",
        # --> also leaves the double-escaped state (to script
        # data), so the next </script> closes.
        f"<script><!--<script>--></script>{FAKE}{REAL_SCRIPT}",
        # Abrupt <!--> / <!---> never enter the escaped state.
        f"<script><!--><script></script>{FAKE}{REAL_SCRIPT}",
        f"<script><!---><script></script>{FAKE}{REAL_SCRIPT}",
        # Lookalike nested names never enter double-escaped.
        f"<script><!--<script-foo></script>{FAKE}{REAL_SCRIPT}",
        f"<script><!--<scriptx></script>{FAKE}{REAL_SCRIPT}",
        f"<script><!--<script1></script>{FAKE}{REAL_SCRIPT}",
    ],
)
def test_escaped_script_end_tags_close(page):
    _assert_only_real(page)


def test_double_escape_end_lookalike_does_not_unwind():
    # </script-foo> in the double-escaped state unwinds nothing:
    # the following </script> only reaches the escaped state, so
    # the call after it is still inside the outer script.
    page = f"<script><!--<script></script-foo>\n{REAL}\n</script>\n{FAKE}\n</script>"
    clean, masked = page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert REAL in clean
    assert FAKE in clean
    assert masked.count("panneauAnime") == 2


async def test_seasons_ignore_inert_and_foreign_fakes():
    page = (
        f"<template>{FAKE_SCRIPT}</template>"
        f"<noscript>{FAKE_SCRIPT}</noscript>"
        f"<svg><script/></svg>"
        f"<math><script>{FAKE}</script></math>"
        f"<script><!--<script></script>\n{REAL}\n</script>"
    )
    seasons = await _seasons(page)
    assert [(s.name, s.url) for s in seasons] == [
        ("Saison 1", "https://example.test/catalogue/alpha/saison1/")
    ]


def test_trapped_contexts_stay_linear():
    pages = [
        "<template>" * 20_000 + FAKE_SCRIPT,
        "<template>" * 10_000 + "</template>" * 10_000 + REAL_SCRIPT,
        "<svg>" * 10_000 + "<script/>" + "</svg>" * 10_000 + REAL_SCRIPT,
        "<noscript>" + FAKE_SCRIPT * 10_000,
        "<script><!--<script></script>" * 10_000 + REAL + "</script>",
        "<math><annotation-xml>" * 10_000 + REAL_SCRIPT,
    ]
    for page in pages:
        start = time.perf_counter()
        clean, masked = page_js_views(page)
        elapsed = time.perf_counter() - start
        assert len(clean) == len(masked) == len(page)
        assert elapsed < LIMIT_S_INERT_CONTEXTS
    # The real call survives the balanced traps.
    for page in pages[1:3]:
        _, masked = page_js_views(page)
        assert masked.count("panneauAnime") == 1


# Fake eps declarations inside JS strings.


def _html_string_decoys(script: str) -> str:
    return f'<script data-source="bdd">{script}</script>'


def test_fake_token_in_string_is_ignored() -> None:
    data = parse_page(
        _html_string_decoys(
            'var x=\', epsJeton = "FAKE"\';var eps1=["lien:11"]; var epsJeton="REAL";'
        )
    )
    assert data.token == "REAL"
    assert data.players == {1: ["lien:11"]}


def test_fake_eps_array_in_string_is_ignored() -> None:
    data = parse_page(
        _html_string_decoys(
            'var x=\'var eps99=["lien:99"]\';var eps1=["https://example.test/v"];'
        )
    )
    assert data.players == {1: ["https://example.test/v"]}


def test_fake_eps_array_in_string_does_not_overwrite_real() -> None:
    data = parse_page(
        _html_string_decoys(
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
    data = parse_page(
        _html_string_decoys(decoy + 'var eps1=["lien:11"]; var epsJeton="REAL";')
    )
    assert data.token == "REAL"
    assert data.players == {1: ["lien:11"]}


def test_fake_final_order_in_string_is_ignored() -> None:
    data = parse_page(
        _html_string_decoys(
            "var x='epsOrdreFinal = true';var eps1=[\"https://example.test/v\"];"
        )
    )
    assert data.final_order is False


def test_real_final_order_still_detected_after_decoy() -> None:
    data = parse_page(
        _html_string_decoys(
            "var x='epsOrdreFinal = false';"
            'var eps1=["https://example.test/v"]; var epsOrdreFinal=true;'
        )
    )
    assert data.final_order is True


def test_fake_token_inside_eps_url_is_ignored() -> None:
    data = parse_page(
        _html_string_decoys(
            'var eps1=["https://example.test/v?q=, epsJeton=\\"FAKE\\""];'
            'var epsJeton="REAL";'
        )
    )
    assert data.token == "REAL"
    assert data.players == {1: ['https://example.test/v?q=, epsJeton="FAKE"']}


def test_only_fake_token_still_raises_missing() -> None:
    with pytest.raises(LinkError, match="epsJeton missing"):
        parse_page(
            _html_string_decoys('var x=\', epsJeton = "FAKE"\';var eps1=["lien:11"];')
        )


def test_only_fake_eps_array_still_raises() -> None:
    with pytest.raises(LinkError, match="No inline epsN"):
        parse_page(_html_string_decoys("var x='var eps99=[\"lien:99\"]';"))


def test_regex_literal_with_quote_does_not_hide_declarations() -> None:
    data = parse_page(
        _html_string_decoys(
            "var r=/\"/; var s=/'/; var t=/`/;"
            'var eps1=["lien:11"]; var epsJeton="REAL";'
        )
    )
    assert data.token == "REAL"
    assert data.players == {1: ["lien:11"]}


def test_division_does_not_hide_declarations() -> None:
    data = parse_page(
        _html_string_decoys(
            'var x=10/2; var y=x/5;var eps1=["lien:11"]; var epsJeton="REAL";'
        )
    )
    assert data.token == "REAL"
    assert data.players == {1: ["lien:11"]}


def test_template_interpolation_decoy_is_ignored() -> None:
    data = parse_page(
        _html_string_decoys(
            'var x=`a${\'var eps99=["lien:99"]\'}b, epsJeton="FAKE"`;'
            'var eps1=["lien:11"]; var epsJeton="REAL";'
        )
    )
    assert data.token == "REAL"
    assert data.players == {1: ["lien:11"]}


# Comment stripping respects quoted names.


def test_quoted_block_comment_kept_real_removed():
    page = (
        'panneauAnime("Saison /* speciale */ 1", "saison1/vostfr");'
        '/* panneauAnime("Piege", "saison9/vostfr"); */'
        "newSPF('Film /* version longue */');"
    )
    assert remove_some_js_comments(page) == (
        'panneauAnime("Saison /* speciale */ 1", "saison1/vostfr");'
        "newSPF('Film /* version longue */');"
    )


def test_quoted_html_comment_kept_real_removed():
    page = (
        'panneauAnime("Saison <!-- speciale --> 1", "saison1/vostfr");'
        '<!-- panneauAnime("Piege", "saison9/vostfr"); -->'
    )
    assert remove_some_js_comments(page) == (
        'panneauAnime("Saison <!-- speciale --> 1", "saison1/vostfr");'
    )


def test_escaped_quote_does_not_end_string():
    page = r"""newSPF('l\'episode /* special */');/* vrai */"""
    assert remove_some_js_comments(page) == r"""newSPF('l\'episode /* special */');"""


def test_apostrophe_in_text_does_not_shelter_comment():
    page = '<p>l\'anime du moment</p>/* panneauAnime("Piege", "s9/vostfr"); */'
    assert remove_some_js_comments(page) == "<p>l'anime du moment</p>"


def test_unterminated_and_line_comment_text_kept():
    # As before: unterminated /* left alone; // is not a comment
    # here (URLs in page text must survive).
    page = "<p>https://example.test/a</p> /* jamais ferme"
    assert remove_some_js_comments(page) == page


async def test_season_name_with_block_comment_survives():
    page = (
        "<p>l'anime</p><script>"
        'panneauAnime("Saison /* speciale */ 1", "saison1/vostfr");'
        '/* panneauAnime("Piege", "saison9/vostfr"); */</script>'
    )
    transport = httpx.MockTransport(lambda r: httpx.Response(200, text=page))
    async with httpx.AsyncClient(transport=transport) as client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/", name="Alpha", client=client
        )
        seasons = await catalogue.seasons()
    assert [(s.name, s.url) for s in seasons] == [
        ("Saison /* speciale */ 1", "https://example.test/catalogue/alpha/saison1/")
    ]


async def test_episode_name_with_block_comment_survives():
    html = (
        "<script>resetListe();\n\t"
        "newSPF('Film /* version longue */');finirListe(1);\n}</script>"
    )
    transport = httpx.MockTransport(lambda r: httpx.Response(404))
    async with httpx.AsyncClient(transport=transport) as client:
        season = Season(
            "https://example.test/catalogue/alpha/saison1/",
            name="saison1",
            series_name="Alpha",
            client=client,
        )
        names = season._get_episodes_names(
            SeasonLangPage(lang_id="vostfr", html=html),
            number_of_episodes=2,
            number_of_episodes_max=2,
        )
    assert names == ["Film /* version longue */", "Episode 1"]


def test_bdd_quoted_block_comment_kept():
    html = (
        '<script data-source="bdd">'
        'var eps1 = ["https://example.test/a/*b*/c"];'
        '/* var eps1 = ["https://evil.test/x"]; */</script>'
    )
    assert parse_page(html).players == {1: ["https://example.test/a/*b*/c"]}


# Fake calls in // comments/strings ignored.


async def test_panneau_anime_in_line_comment_and_strings_ignored():
    page = (
        "<p>l'anime du moment</p><script>\n"
        'panneauAnime("Saison // speciale 1", "saison1/vostfr");\n'
        '// panneauAnime("Piege ligne", "saison9/vostfr");\n'
        'var a = \'panneauAnime("Piege chaine", "saison8/vostfr");\';\n'
        'var b = `panneauAnime("Piege template", "saison7/vostfr");`;\n'
        'panneauAnime("Saison 2", "saison2/vf");\n</script>'
    )
    seasons = await _seasons(page)
    assert [(s.name, s.url) for s in seasons] == [
        ("Saison // speciale 1", "https://example.test/catalogue/alpha/saison1/"),
        ("Saison 2", "https://example.test/catalogue/alpha/saison2/"),
    ]


async def test_panneau_anime_only_in_comment_and_string_is_no_season():
    page = (
        "<script>\n"
        '// panneauAnime("Piege ligne", "saison9/vostfr");\n'
        'var a = \'panneauAnime("Piege chaine", "saison8/vostfr");\';\n'
        "</script>"
    )
    assert await _seasons(page) == []


async def test_panneau_anime_after_unterminated_block_comment_ignored():
    page = (
        "<script>"
        'panneauAnime("Saison 1", "saison1/vostfr");'
        '/* jamais ferme panneauAnime("Piege", "saison9/vostfr");'
        "</script>"
    )
    seasons = await _seasons(page)
    assert [(s.name, s.url) for s in seasons] == [
        ("Saison 1", "https://example.test/catalogue/alpha/saison1/")
    ]


async def test_reset_liste_in_line_comment_and_template_ignored():
    html = (
        "<script>resetListe();\n\t"
        "newSPF('Film // version longue');finirListe(1);\n}\n"
        "// resetListe();\n\tfinirListe(99);\n}\n"
        "var x = `resetListe();\n\tfinirListe(98);\n}`;\n</script>"
    )
    assert await _names(html) == ["Film // version longue", "Episode 1"]


async def test_reset_liste_only_in_comment_and_template_is_unavailable():
    html = (
        "<script>\n"
        "// resetListe();\n\tfinirListe(99);\n}\n"
        "var x = `resetListe();\n\tfinirListe(98);\n}`;\n</script>"
    )
    with pytest.raises(
        EpisodeDataUnavailableError, match="Could not find episode names"
    ):
        await _names(html)


# Fake markers in quoted script attributes.


async def test_panneau_anime_in_single_quoted_attribute_ignored():
    page = (
        '<script data-x=\'>panneauAnime("Fake", "saison9/vostfr");\'>'
        'panneauAnime("Saison 1", "saison1/vostfr");</script>'
    )
    seasons = await _seasons(page)
    assert [(s.name, s.url) for s in seasons] == [
        ("Saison 1", "https://example.test/catalogue/alpha/saison1/")
    ]


async def test_reset_liste_in_double_quoted_attribute_ignored():
    html = (
        "<script data-x=\">resetListe();\n\tnewSPF('Fake');finirListe(1);\n}\">"
        "resetListe();\n\tnewSPF('Film');finirListe(1);\n}</script>"
    )
    assert await _names(html) == ["Film", "Episode 1"]


@pytest.mark.parametrize(
    "page",
    [
        # ">" inside a single- / double-quoted attribute value.
        "<script data-x='>var fake = 1;'>var real = 2;</script>",
        '<script data-x=">var fake = 1;">var real = 2;</script>',
        # The other quote character inside a quoted value is inert.
        (
            '<script data-x="l\'anime > fake" data-y=\'dire "bonjour" > fake\'>'
            "var real = 2;</script>"
        ),
        # Spaces around "=", several attributes, space before ">".
        ("<script type = \"text/javascript\" data-x = '>fake' >var real = 2;</script>"),
        # A closing tag inside a quoted value neither ends the
        # opening tag nor closes the script.
        "<script data-x='</script>var fake;'>var real = 2;</script>",
    ],
)
def test_quoted_attribute_gt_does_not_start_script_content(page):
    clean, masked = page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert "fake" not in clean
    assert "var real = 2;" in clean


@pytest.mark.parametrize(
    "page",
    [
        # An apostrophe in an unquoted value opens no quote: the
        # ">" still ends the tag and the real content survives.
        "<script data-x=don't>var real = 2;</script>",
        "<script data-x=a='>var real = 2;</script>",
        # Valueless / unquoted attributes keep working.
        "<script async src=/x.js>var real = 2;</script>",
    ],
)
def test_unquoted_attribute_quotes_stay_inert(page):
    clean, _ = page_js_views(page)
    assert "var real = 2;" in clean


@pytest.mark.parametrize(
    "page",
    [
        "<script data-x='>var fake = 1;</script>",
        '<script data-x=">var fake = 1;</script>',
    ],
)
def test_unterminated_quoted_attribute_yields_no_content(page):
    clean, masked = page_js_views(page)
    assert clean.strip() == ""
    assert masked.strip() == ""


# Fake scripts outside HTML script context.

FAKE_OUTSIDE_SCRIPT_CONTEXT = 'panneauAnime("Fake", "saison9/vostfr");'
REAL_OUTSIDE_SCRIPT_CONTEXT = 'panneauAnime("Saison 1", "saison1/vostfr");'
REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT = f"<script>{REAL_OUTSIDE_SCRIPT_CONTEXT}</script>"
LIMIT_S_OUTSIDE_SCRIPT_CONTEXT = 1.0


def _assert_only_real_outside_script_context(page: str) -> None:
    clean, masked = page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert "Fake" not in clean
    assert masked.count("panneauAnime") == 1
    assert REAL_OUTSIDE_SCRIPT_CONTEXT in clean


@pytest.mark.parametrize(
    "page",
    [
        # Custom / lookalike element names are not script elements:
        # their text is page text, and an unterminated comment in it
        # must not mask the real script after the element.
        f"<script-foo>/* {FAKE_OUTSIDE_SCRIPT_CONTEXT}</script-foo>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<script.foo>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script.foo>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<script:foo>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script:foo>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<script=foo>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script=foo>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<script_foo>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script_foo>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        # A vertical tab / NBSP is part of the tag name in HTML,
        # not whitespace delimiting a script name.
        f"<script\x0b>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<script\u00a0>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        # Raw-text and RCDATA elements: nested markup is text.
        f"<textarea><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></textarea>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<style><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></style>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<title><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></title>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<TEXTAREA><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></TEXTAREA>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        # The fake opening has no close of its own before the real
        # script: it must not swallow (and mask) the real one.
        f"<textarea><script>/*</textarea>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<style><script>/*</style>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<title><script>/*</title>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        # A self-closing flag on a raw-text element is ignored.
        f"<textarea/><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></textarea>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<style/><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></style>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        # Lookalike end tags do not end the raw-text element.
        (
            f"<textarea></textarea-foo><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></textarea>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}"
        ),
        (
            f"<style></style.foo><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></style>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}"
        ),
        # Conforming raw-text end tags (attributes / solidus) do.
        f"<style><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></style foo>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<title><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></title/>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<textarea><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></textarea >{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        # Quoted attribute values of other tags are not markup.
        f'<div title="<script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>">{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}',
        f"<div title='<script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>'>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f'<div title="<script>/*">{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}',
        f"<a data-x = \"<script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>\" href='/x'>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        # Unquoted values and attribute-name positions likewise.
        f"<div data-x=<script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<div <script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        # Attribute of a raw-text opening tag: the quoted ``>`` and
        # fake script stay attribute text, the element stays raw.
        (
            f'<textarea data-x="><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>"></textarea>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}'
        ),
        # Other raw-text elements likewise.
        f"<xmp><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></xmp>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<iframe><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></iframe>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        # HTML comments and bogus markup carry no script.
        f"<!-- <script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script> -->{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<!-- <script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script> --!>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<?php <script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script> ?>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"< script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"</script>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"</>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        # A stray end tag's quoted attribute is not markup either.
        f'</div title="<script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>">{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}',
    ],
)
def test_fake_scripts_outside_script_context_ignored(page):
    _assert_only_real_outside_script_context(page)


@pytest.mark.parametrize(
    "opening",
    [
        "<script>",
        "<script >",
        "<script\t\n\f\r>",
        "<script/>",
        "<script/foo>",
        "<script async src='/x.js'>",
        "<SCRIPT>",
        "<ScRiPt type='text/javascript'>",
    ],
)
def test_real_script_openings_preserved(opening):
    clean, masked = page_js_views(f"{opening}{REAL_OUTSIDE_SCRIPT_CONTEXT}</script>")
    assert REAL_OUTSIDE_SCRIPT_CONTEXT in clean
    assert masked.count("panneauAnime") == 1


@pytest.mark.parametrize(
    "page",
    [
        f"<my-el>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}</my-el>",
        f"<script-foo>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}</script-foo>",
        f"<div title='x'>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}</div>",
        f"<p>l'anime</p>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<!-->{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<!--->{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
    ],
)
def test_real_script_inside_other_elements_preserved(page):
    _assert_only_real_outside_script_context(page)


@pytest.mark.parametrize(
    "closing",
    [
        "</script>",
        "</script >",
        "</script\t\n>",
        "</script/>",
        "</script / >",
        "</script/foo>",
        "</script foo>",
        '</script foo="a>b">',
        f"</script foo='>{FAKE_OUTSIDE_SCRIPT_CONTEXT}'>",
        "</SCRIPT FOO>",
    ],
)
def test_conforming_script_end_tags_close_the_script(closing):
    page = f"<script>var real = 1;{closing}{FAKE_OUTSIDE_SCRIPT_CONTEXT}{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}"
    clean, masked = page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert "var real = 1;" in clean
    assert "Fake" not in clean
    assert masked.count("panneauAnime") == 1
    assert REAL_OUTSIDE_SCRIPT_CONTEXT in clean


@pytest.mark.parametrize(
    "closing",
    [
        "</script-foo>",
        "</script.foo>",
        "</script:foo>",
        "</script=foo>",
        "</script\x0b>",
        "</script\u00a0>",
    ],
)
def test_lookalike_end_tags_do_not_close_the_script(closing):
    # Still inside the same script element: the call after the
    # lookalike end tag (here in a string, as on real pages) is
    # real JavaScript.
    clean, masked = page_js_views(
        f'<script>var s = "{closing}";{REAL_OUTSIDE_SCRIPT_CONTEXT}</script>'
    )
    assert REAL_OUTSIDE_SCRIPT_CONTEXT in clean
    assert masked.count("panneauAnime") == 1


@pytest.mark.parametrize(
    "page",
    [
        # Unterminated raw-text element: the rest is its text.
        f"<textarea><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>",
        f"<style><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>",
        f"<title><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>",
        # Unterminated quoted attribute: the rest is attribute text.
        f'<div title="<script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>',
        f'<div title="unterminated>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}',
        # Unterminated script opening tag: no content at all.
        f"<script data-x='>{FAKE_OUTSIDE_SCRIPT_CONTEXT}",
        f"<script {FAKE_OUTSIDE_SCRIPT_CONTEXT}",
        # ``<plaintext>`` turns the rest of the page into text.
        f"<plaintext>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
        f"<plaintext>text</plaintext>{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}",
    ],
)
def test_malformed_pages_yield_no_fake_js(page):
    clean, masked = page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert "panneauAnime" not in clean
    assert "panneauAnime" not in masked


def test_unterminated_script_content_still_reads_to_eof():
    clean, _ = page_js_views(f"<script>{REAL_OUTSIDE_SCRIPT_CONTEXT}")
    assert REAL_OUTSIDE_SCRIPT_CONTEXT in clean


async def test_seasons_ignore_fakes_outside_script_context():
    page = (
        f"<textarea><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></textarea>"
        f'<div title="<script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>"></div>'
        f"<script-foo>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script-foo>"
        f"<style><script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script></style>"
        f"{REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT}"
    )
    seasons = await _seasons(page)
    assert [(s.name, s.url) for s in seasons] == [
        ("Saison 1", "https://example.test/catalogue/alpha/saison1/")
    ]


def test_trapped_fake_contexts_stay_linear():
    pages = [
        '<div title="<script>">' * 10_000 + REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT,
        "<script-foo>" * 20_000 + REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT,
        "<textarea>" + f"<script>{FAKE_OUTSIDE_SCRIPT_CONTEXT}</script>" * 10_000,
        "<" + "a" * 200_000 + ">" + REAL_SCRIPT_OUTSIDE_SCRIPT_CONTEXT,
        "<script>"
        + "</script-foo>" * 20_000
        + REAL_OUTSIDE_SCRIPT_CONTEXT
        + "</script>",
    ]
    for page in pages:
        start = time.perf_counter()
        clean, masked = page_js_views(page)
        elapsed = time.perf_counter() - start
        assert len(clean) == len(masked) == len(page)
        assert elapsed < LIMIT_S_OUTSIDE_SCRIPT_CONTEXT
    # The real call survives the attribute / custom-element traps.
    for page in pages[:2]:
        _, masked = page_js_views(page)
        assert masked.count("panneauAnime") == 1


# JS HTML-like comments in the bdd script.


def _html_html_like_comment(script: str) -> str:
    return f'<script data-source="bdd">{script}</script>'


def test_html_like_comment_fake_eps_does_not_overwrite_real() -> None:
    # The reported case: real eps1 first, then an unterminated
    # HTML-like comment carrying a fake eps1 (no "-->", no newline).
    data = parse_page(
        _html_html_like_comment(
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
    assert parse_page(_html_html_like_comment(script)).players == {
        1: ["https://example.test/real"],
        2: ["https://example.test/real2"],
    }


def test_html_like_comment_fake_token_is_invisible() -> None:
    data = parse_page(
        _html_html_like_comment(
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
        _html_html_like_comment(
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
def test_marker_inside_string_template_or_regex_is_preserved_html_like_comment(
    decoy: str,
) -> None:
    # The marker is data here: the rest of the line (the real eps1
    # declaration) must not be blanked as a comment.
    script = decoy + 'var eps1 = ["https://example.test/real"];'
    assert parse_page(_html_html_like_comment(script)).players == {
        1: ["https://example.test/real"]
    }


def test_marker_inside_episode_url_is_preserved_html_like_comment() -> None:
    script = (
        'var eps1 = ["https://example.test/<!--"]; '
        'var eps2 = ["https://example.test/real2"];'
    )
    assert parse_page(_html_html_like_comment(script)).players == {
        1: ["https://example.test/<!--"],
        2: ["https://example.test/real2"],
    }


def test_spaced_less_than_bang_decrement_is_not_a_comment() -> None:
    # Only the contiguous "<!--" opens a comment; "< !--" is the
    # comparison/negation/decrement operator sequence.
    script = 'var ok = 1 < !--x; var eps1 = ["https://example.test/real"];'
    assert parse_page(_html_html_like_comment(script)).players == {
        1: ["https://example.test/real"]
    }


# Episode parsing must respect quoted strings.

pytest_plugins = ("pytest_asyncio",)


def _names_html(calls: str, *, trailing: str = "\n}") -> str:
    return f"<script>resetListe();\n\t{calls}{trailing}</script>"


async def _episode_names(html: str, count: int) -> list[str]:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    ) as client:
        season = Season(
            "https://example.test/catalogue/test/saison1/",
            name="saison1",
            series_name="test",
            client=client,
        )
        page = SeasonLangPage(lang_id="vostfr", html=html)
        return season._get_episodes_names(
            page, number_of_episodes=count, number_of_episodes_max=count
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("calls", "expected"),
    [
        ("newSPF('Film; partie 1');finirListe(1);", ["Film; partie 1", "Episode 1"]),
        ('newSPF("Film\npartie 1");finirListe(1);', ["Film\npartie 1", "Episode 1"]),
        (
            "newSPF('l\\'épisode; spécial');finirListe(1);",
            ["l'épisode; spécial", "Episode 1"],
        ),
        ("newSPF('Film } ; suite');finirListe(1);", ["Film } ; suite", "Episode 1"]),
    ],
)
async def test_special_name_with_separator_inside_quotes(calls, expected):
    assert await _episode_names(_names_html(calls), 2) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("calls", "expected"),
    [
        ("creerListe(1, 1);finirListe(2)", ["Episode 1", "Episode 2"]),
        ("creerListe(1, 1)\nfinirListe(2)", ["Episode 1", "Episode 2"]),
        ("creerListe(1, 1);newSPF('Film')", ["Episode 1", "Film"]),
    ],
)
async def test_last_call_without_terminator_is_kept(calls, expected):
    assert await _episode_names(_names_html(calls, trailing="}"), 2) == expected


@pytest.mark.asyncio
async def test_multiline_call_and_comment_do_not_break_splitting():
    calls = "// l'épisode; spécial\ncreerListe(1,\n2)\nfinirListe(3);"
    assert await _episode_names(_names_html(calls), 3) == [
        "Episode 1",
        "Episode 2",
        "Episode 3",
    ]


def test_eps_url_with_semicolon_is_kept():
    html = (
        '<script data-source="bdd">'
        'var eps1 = ["https://example.test/v?a=1;b=2", "https://example.test/x];y"];'
        'var eps2 = ["https://example.test/w;z"];'
        "</script>"
    )
    assert parse_page(html).players == {
        1: ["https://example.test/v?a=1;b=2", "https://example.test/x];y"],
        2: ["https://example.test/w;z"],
    }


def test_eps_array_without_trailing_semicolon():
    html = (
        '<script data-source="bdd">'
        'var eps1 = ["https://example.test/v;a"]\n'
        'var eps2 = ["lien:21"]\n'
        'var epsJeton = "fixture";</script>'
    )
    assert parse_page(html).players == {
        1: ["https://example.test/v;a"],
        2: ["lien:21"],
    }
    html = '<script data-source="bdd">var eps1 = ["https://example.test/v;a"]}</script>'
    assert parse_page(html).players == {1: ["https://example.test/v;a"]}


@pytest.mark.parametrize(
    "declaration",
    [
        "var eps1 = ['lien:11'];",
        'var eps1 = ["https://example.test/v"].concat(["https://example.test/w"]);',
        'var eps1 = ["https://example.test/v";',
    ],
)
def test_eps_unsupported_syntax_still_raises_quoted_strings(declaration):
    html = f'<script data-source="bdd">{declaration}</script>'
    with pytest.raises(LinkError):
        parse_page(html)
