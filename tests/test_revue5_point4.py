"""Revue 5 point 4: inert / foreign / double-escaped fake scripts.

``page_js_views`` walked HTML context (tour 5 vague 2 point 3) but
had no notion of inert or foreign content: a script inside
``<template>`` (inert, nested templates included) or ``<noscript>``
(raw text while scripting is enabled) was read as JavaScript, a
self-closing ``<svg><script/></svg>`` / ``<math><script/></math>``
swallowed the real script after it (the self-closing flag is
honoured in foreign content, ignored in HTML), and the
script-data double-escaped state was missing, so
``<script><!--<script></script>`` + newline + ``REAL`` lost the
call (the first ``</script>`` only leaves the double-escaped
state; the newline matters because ``<!--`` is also a JS
line comment).

The scanner now tracks a bounded context stack (template, svg/math
foreign content, HTML/MathML integration points, breakout tags,
CDATA in foreign content), treats ``noscript`` as raw text in HTML
context, and scans script data through the escaped /
double-escaped states. A non-self-closing SVG script still counts:
it executes. A MathML script does not.
"""

import time

import pytest

from anime_sama_api.link_resolver import page_js_views
from tests.helpers import _seasons

FAKE = 'panneauAnime("Fake", "saison9/vostfr");'
REAL = 'panneauAnime("Saison 1", "saison1/vostfr");'
REAL_SCRIPT = f"<script>{REAL}</script>"
FAKE_SCRIPT = f"<script>{FAKE}</script>"
LIMIT_S = 1.0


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
        assert elapsed < LIMIT_S
    # The real call survives the balanced traps.
    for page in pages[1:3]:
        _, masked = page_js_views(page)
        assert masked.count("panneauAnime") == 1
