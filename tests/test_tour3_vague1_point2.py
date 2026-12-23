"""Tour 3 vague 1 point 2: fake calls in // comments/strings ignored.

``Catalogue.seasons()`` and ``Season._get_episodes_names()`` located
``panneauAnime``/``resetListe`` on the page after stripping only
``/* */`` and ``<!-- -->`` comments, so a fake call inside a ``//``
line comment or a JS string/template literal was read as real (for
``resetListe`` it even won, being the last match). Calls are now
located on the masked JS view (comment/string contents blanked) and
read from the comment-free view at the same offsets, like the bdd
declarations; a real name containing ``//`` survives.
"""

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.season import (
    EpisodeDataUnavailableError,
    Season,
    SeasonLangPage,
)


async def _seasons(page: str):
    transport = httpx.MockTransport(lambda r: httpx.Response(200, text=page))
    async with httpx.AsyncClient(transport=transport) as client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/", name="Alpha", client=client
        )
        return await catalogue.seasons()


async def _names(html: str):
    transport = httpx.MockTransport(lambda r: httpx.Response(404))
    async with httpx.AsyncClient(transport=transport) as client:
        season = Season(
            "https://example.test/catalogue/alpha/saison1/",
            name="saison1",
            series_name="Alpha",
            client=client,
        )
        return season._get_episodes_names(
            SeasonLangPage(lang_id="vostfr", html=html),
            number_of_episodes=2,
            number_of_episodes_max=2,
        )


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
