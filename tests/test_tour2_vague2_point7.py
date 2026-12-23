"""Tour 2 vague 2 point 7: comment stripping respects quoted names.

``remove_some_js_comments`` regex-removed every ``/* ... */`` /
``<!-- ... -->`` span, corrupting names containing that text inside
quotes. The bdd script's quote-aware scanner is now shared from
``utils``; an apostrophe in page text (``l'anime``) must not open a
string sheltering a following real comment.
"""

import httpx

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.link_resolver import parse_page
from anime_sama_api.season import Season, SeasonLangPage
from anime_sama_api.utils import remove_some_js_comments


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
