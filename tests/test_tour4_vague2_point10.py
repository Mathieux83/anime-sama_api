"""Tour 4 vague 2 point 10: fake markers in quoted script attributes.

``page_js_views`` ended the opening ``<script ...>`` tag at the first
``>``, even inside a quoted attribute value, so the rest of the
attribute was read as JavaScript: ``<script data-x='>panneauAnime
("Fake", "saison9/vostfr");'>`` created a phantom season and a
``resetListe``/``newSPF`` pair in a double-quoted attribute created a
phantom episode name, while the real markers after the true tag end
were swallowed by the dangling quote. The opening-tag scan is now
quote-aware (single and double quotes, only as attribute values);
real markers after the tag are preserved.
"""

import pytest

from anime_sama_api.link_resolver import page_js_views
from tests.helpers import _names, _seasons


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
