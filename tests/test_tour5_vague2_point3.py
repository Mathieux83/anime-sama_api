"""Tour 5 vague 2 point 3: fake scripts outside HTML script context.

``page_js_views`` searched ``<script\\b`` anywhere in the page, so a
``panneauAnime`` call inside a ``<script-foo>`` custom element, a
``<textarea>``/``<style>``/``<title>`` raw-text element or another
tag's attribute value was read as JavaScript -- and an unterminated
``/*`` in such a fake could swallow the real script after it, since
``</script-foo>`` never ended the fake span. Symmetrically,
``</script foo>`` (an end tag with attributes, which closes the
script in HTML tokenization) did not close a real script, so page
text after it was read as JavaScript and could mask later calls.

The scanner now walks HTML context: exact tag names (whitespace,
``/`` or ``>`` after the name), quote-aware tag ends for every tag,
raw-text/RCDATA elements skipped to their conforming end tag, and
conforming script end tags (attributes and trailing solidus
included). Real scripts -- including inside custom elements -- are
preserved, and the scan stays linear on trapped pages.
"""

import time

import pytest

from anime_sama_api.link_resolver import page_js_views
from tests.helpers import _seasons

FAKE = 'panneauAnime("Fake", "saison9/vostfr");'
REAL = 'panneauAnime("Saison 1", "saison1/vostfr");'
REAL_SCRIPT = f"<script>{REAL}</script>"
LIMIT_S = 1.0


def _assert_only_real(page: str) -> None:
    clean, masked = page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert "Fake" not in clean
    assert masked.count("panneauAnime") == 1
    assert REAL in clean


@pytest.mark.parametrize(
    "page",
    [
        # Custom / lookalike element names are not script elements:
        # their text is page text, and an unterminated comment in it
        # must not mask the real script after the element.
        f"<script-foo>/* {FAKE}</script-foo>{REAL_SCRIPT}",
        f"<script.foo>{FAKE}</script.foo>{REAL_SCRIPT}",
        f"<script:foo>{FAKE}</script:foo>{REAL_SCRIPT}",
        f"<script=foo>{FAKE}</script=foo>{REAL_SCRIPT}",
        f"<script_foo>{FAKE}</script_foo>{REAL_SCRIPT}",
        # A vertical tab / NBSP is part of the tag name in HTML,
        # not whitespace delimiting a script name.
        f"<script\x0b>{FAKE}</script>{REAL_SCRIPT}",
        f"<script\u00a0>{FAKE}</script>{REAL_SCRIPT}",
        # Raw-text and RCDATA elements: nested markup is text.
        f"<textarea><script>{FAKE}</script></textarea>{REAL_SCRIPT}",
        f"<style><script>{FAKE}</script></style>{REAL_SCRIPT}",
        f"<title><script>{FAKE}</script></title>{REAL_SCRIPT}",
        f"<TEXTAREA><script>{FAKE}</script></TEXTAREA>{REAL_SCRIPT}",
        # The fake opening has no close of its own before the real
        # script: it must not swallow (and mask) the real one.
        f"<textarea><script>/*</textarea>{REAL_SCRIPT}",
        f"<style><script>/*</style>{REAL_SCRIPT}",
        f"<title><script>/*</title>{REAL_SCRIPT}",
        # A self-closing flag on a raw-text element is ignored.
        f"<textarea/><script>{FAKE}</script></textarea>{REAL_SCRIPT}",
        f"<style/><script>{FAKE}</script></style>{REAL_SCRIPT}",
        # Lookalike end tags do not end the raw-text element.
        (f"<textarea></textarea-foo><script>{FAKE}</script></textarea>{REAL_SCRIPT}"),
        (f"<style></style.foo><script>{FAKE}</script></style>{REAL_SCRIPT}"),
        # Conforming raw-text end tags (attributes / solidus) do.
        f"<style><script>{FAKE}</script></style foo>{REAL_SCRIPT}",
        f"<title><script>{FAKE}</script></title/>{REAL_SCRIPT}",
        f"<textarea><script>{FAKE}</script></textarea >{REAL_SCRIPT}",
        # Quoted attribute values of other tags are not markup.
        f'<div title="<script>{FAKE}</script>">{REAL_SCRIPT}',
        f"<div title='<script>{FAKE}</script>'>{REAL_SCRIPT}",
        f'<div title="<script>/*">{REAL_SCRIPT}',
        f"<a data-x = \"<script>{FAKE}</script>\" href='/x'>{REAL_SCRIPT}",
        # Unquoted values and attribute-name positions likewise.
        f"<div data-x=<script>{FAKE}</script>>{REAL_SCRIPT}",
        f"<div <script>{FAKE}</script>>{REAL_SCRIPT}",
        # Attribute of a raw-text opening tag: the quoted ``>`` and
        # fake script stay attribute text, the element stays raw.
        (f'<textarea data-x="><script>{FAKE}</script>"></textarea>{REAL_SCRIPT}'),
        # Other raw-text elements likewise.
        f"<xmp><script>{FAKE}</script></xmp>{REAL_SCRIPT}",
        f"<iframe><script>{FAKE}</script></iframe>{REAL_SCRIPT}",
        # HTML comments and bogus markup carry no script.
        f"<!-- <script>{FAKE}</script> -->{REAL_SCRIPT}",
        f"<!-- <script>{FAKE}</script> --!>{REAL_SCRIPT}",
        f"<?php <script>{FAKE}</script> ?>{REAL_SCRIPT}",
        f"< script>{FAKE}</script>{REAL_SCRIPT}",
        f"</script>{REAL_SCRIPT}",
        f"</>{REAL_SCRIPT}",
        # A stray end tag's quoted attribute is not markup either.
        f'</div title="<script>{FAKE}</script>">{REAL_SCRIPT}',
    ],
)
def test_fake_scripts_outside_script_context_ignored(page):
    _assert_only_real(page)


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
    clean, masked = page_js_views(f"{opening}{REAL}</script>")
    assert REAL in clean
    assert masked.count("panneauAnime") == 1


@pytest.mark.parametrize(
    "page",
    [
        f"<my-el>{REAL_SCRIPT}</my-el>",
        f"<script-foo>{REAL_SCRIPT}</script-foo>",
        f"<div title='x'>{REAL_SCRIPT}</div>",
        f"<p>l'anime</p>{REAL_SCRIPT}",
        f"<!-->{REAL_SCRIPT}",
        f"<!--->{REAL_SCRIPT}",
    ],
)
def test_real_script_inside_other_elements_preserved(page):
    _assert_only_real(page)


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
        f"</script foo='>{FAKE}'>",
        "</SCRIPT FOO>",
    ],
)
def test_conforming_script_end_tags_close_the_script(closing):
    page = f"<script>var real = 1;{closing}{FAKE}{REAL_SCRIPT}"
    clean, masked = page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert "var real = 1;" in clean
    assert "Fake" not in clean
    assert masked.count("panneauAnime") == 1
    assert REAL in clean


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
    clean, masked = page_js_views(f'<script>var s = "{closing}";{REAL}</script>')
    assert REAL in clean
    assert masked.count("panneauAnime") == 1


@pytest.mark.parametrize(
    "page",
    [
        # Unterminated raw-text element: the rest is its text.
        f"<textarea><script>{FAKE}</script>",
        f"<style><script>{FAKE}</script>",
        f"<title><script>{FAKE}</script>",
        # Unterminated quoted attribute: the rest is attribute text.
        f'<div title="<script>{FAKE}</script>',
        f'<div title="unterminated>{REAL_SCRIPT}',
        # Unterminated script opening tag: no content at all.
        f"<script data-x='>{FAKE}",
        f"<script {FAKE}",
        # ``<plaintext>`` turns the rest of the page into text.
        f"<plaintext>{REAL_SCRIPT}",
        f"<plaintext>text</plaintext>{REAL_SCRIPT}",
    ],
)
def test_malformed_pages_yield_no_fake_js(page):
    clean, masked = page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert "panneauAnime" not in clean
    assert "panneauAnime" not in masked


def test_unterminated_script_content_still_reads_to_eof():
    clean, _ = page_js_views(f"<script>{REAL}")
    assert REAL in clean


async def test_seasons_ignore_fakes_outside_script_context():
    page = (
        f"<textarea><script>{FAKE}</script></textarea>"
        f'<div title="<script>{FAKE}</script>"></div>'
        f"<script-foo>{FAKE}</script-foo>"
        f"<style><script>{FAKE}</script></style>"
        f"{REAL_SCRIPT}"
    )
    seasons = await _seasons(page)
    assert [(s.name, s.url) for s in seasons] == [
        ("Saison 1", "https://example.test/catalogue/alpha/saison1/")
    ]


def test_trapped_fake_contexts_stay_linear():
    pages = [
        '<div title="<script>">' * 10_000 + REAL_SCRIPT,
        "<script-foo>" * 20_000 + REAL_SCRIPT,
        "<textarea>" + f"<script>{FAKE}</script>" * 10_000,
        "<" + "a" * 200_000 + ">" + REAL_SCRIPT,
        "<script>" + "</script-foo>" * 20_000 + REAL + "</script>",
    ]
    for page in pages:
        start = time.perf_counter()
        clean, masked = page_js_views(page)
        elapsed = time.perf_counter() - start
        assert len(clean) == len(masked) == len(page)
        assert elapsed < LIMIT_S
    # The real call survives the attribute / custom-element traps.
    for page in pages[:2]:
        _, masked = page_js_views(page)
        assert masked.count("panneauAnime") == 1
