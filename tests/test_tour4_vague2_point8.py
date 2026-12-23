"""Tour 4 vague 2 point 8: JS views must not amplify memory ~35x.

``_js_views`` kept two ``list(source)`` (one 1-char ``str`` slot per
character per view) and ``_page_js_views`` nested that inside two more
page-sized lists: a 1 MiB page peaked at 34.8 MiB, extrapolating to
~335 MiB at the 10 MiB body cap. Blanking is now recorded as merged
spans in flat ``array('I')`` pairs and each view is rebuilt in bounded
chunks, so the peak stays a small multiple of the page. Offsets,
lengths, newline positions and fake-marker masking are unchanged.
"""

import tracemalloc

import pytest

from anime_sama_api.link_resolver import (
    LinkError,
    _js_views,
    _page_js_views,
    parse_page,
)

MIB = 1024 * 1024
# Before: ~34.8 MiB peak for a 1 MiB page. The bound leaves generous
# margin over the span-based peak (a few MiB) while still refusing
# anything close to the old amplification.
PEAK_LIMIT = 12 * MIB


def _peak(callable_):
    tracemalloc.start()
    try:
        result = callable_()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return result, peak


def test_page_views_peak_is_bounded():
    # Template filler exercises per-character blanking: merged spans
    # must keep it one span, not one entry per character.
    page = (
        "<script>var s=`" + "a" * MIB + "`;"
        "panneauAnime('Name','/catalogue/name/');</script>"
    )
    (clean, masked), peak = _peak(lambda: _page_js_views(page))
    assert peak < PEAK_LIMIT
    assert len(clean) == len(masked) == len(page)
    assert "panneauAnime" in masked
    assert "'Name'" in clean
    assert "'Name'" not in masked


def test_js_views_peak_is_bounded_with_many_tiny_strings():
    # Adversarial span density: one blanked character per 4-char
    # statement, ~262k spans on a 1 MiB source. Span storage and the
    # chunked rebuild must stay bounded, not one piece object per span
    # retained to the end.
    source = "'a';" * (MIB // 4)
    (clean, masked), peak = _peak(lambda: _js_views(source))
    assert peak < PEAK_LIMIT
    assert clean == source
    assert masked == "' ';" * (MIB // 4)


def test_js_views_semantics_and_offsets_preserved():
    source = (
        "var a='x y'; // fake eps1\n"
        "var b=`t ${'u'} v`; /* block\ncomment */ "
        "var r=/a\\/b/; panneauAnime('N','/l/');"
    )
    clean, masked = _js_views(source)
    assert len(clean) == len(masked) == len(source)
    # Newlines survive at the same offsets in both views.
    for view in (clean, masked):
        assert [i for i, c in enumerate(view) if c == "\n"] == [
            i for i, c in enumerate(source) if c == "\n"
        ]
    # Comments blanked in both views; values readable on clean.
    assert "fake" not in clean and "fake" not in masked
    assert "block" not in clean and "comment" not in clean
    assert "'x y'" in clean and "`t ${'u'} v`" in clean
    assert "/a\\/b/" in clean
    # String/template/regex contents masked, delimiters and the
    # interpolation code kept; the real call stays visible.
    assert "'   '" in masked
    assert "`  ${' '}  `" in masked
    assert "/    /" in masked
    assert masked.index("panneauAnime") == source.index("panneauAnime")
    assert "'N'" in clean and "'N'" not in masked


def test_js_views_keep_non_ascii_and_surrogate_offsets():
    source = "var a='é\U0001f600\ud800'; var b=1;"
    clean, masked = _js_views(source)
    assert clean == source
    assert len(masked) == len(source)
    assert masked == "var a='   '; var b=1;"


def test_unterminated_comment_semantics_preserved():
    with pytest.raises(LinkError):
        _js_views("var a=1; /* open")
    clean, masked = _page_js_views(
        "<script>var a=1; /* open panneauAnime('F','/f/')</script>"
    )
    assert "panneauAnime" not in clean
    assert "panneauAnime" not in masked


def test_page_fake_panneau_markers_stay_invisible():
    page = (
        "<p>panneauAnime('page','/page/')</p>"
        "<script>// panneauAnime('comment','/comment/')\n"
        "var s=\"panneauAnime('string','/string/')\";"
        "panneauAnime('Real','/catalogue/real/');</script>"
    )
    clean, masked = _page_js_views(page)
    assert len(clean) == len(masked) == len(page)
    assert masked.count("panneauAnime") == 1
    real = page.rindex("panneauAnime")
    assert masked.index("panneauAnime") == real
    assert clean[real:].startswith("panneauAnime('Real','/catalogue/real/')")


def test_parse_page_fake_eps_markers_stay_invisible():
    html = (
        '<script data-source="bdd">'
        'var fake = \'var eps1 = ["lien:99"]; var epsJeton = "fake";\';'
        '// var eps2 = ["lien:98"];\n'
        'var epsJeton = "tok"; var eps1 = ["lien:1"];'
        "</script>"
    )
    data = parse_page(html)
    assert data.token == "tok"
    assert data.players == {1: ["lien:1"]}
