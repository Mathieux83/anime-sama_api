"""Revue 3 point 1: ``_SCRIPT_RE`` quadratic on unterminated openings.

The whole-page script extraction used
``<script\\b[^>]*>(.*?)(?:</script\\s*>|\\Z)``: on a trapped page of
repeated ``<script `` with no ``>`` anywhere, every occurrence
rescanned ``[^>]*`` to end of file -- O(n^2) inside the 10 MiB body
cap, on the ``seasons()`` and episode-names paths. Extraction is now
a linear scanner with the same spans: only script contents are JS,
fake markers in comments/strings/templates stay masked, an
unterminated script still reads to end of file, and an opening tag
with no ``>`` yields no content.
"""

import time

from anime_sama_api.link_resolver import page_js_views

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
