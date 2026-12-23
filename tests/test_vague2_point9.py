"""Vague 2 point 9: episode parsing must respect quoted strings.

The resetListe block was split on every ';' and newline, so a special
episode name containing either broke, and the unconditional [:-1] drop
lost a final call with no terminator. The epsN arrays were matched by a
[^;]*? regex, so a direct URL containing ';' was rejected. Calls are
now split by a quote-aware tokenizer and epsN arrays are read with
json raw_decode.
"""

import httpx
import pytest

from anime_sama_api.link_resolver import LinkError, parse_page
from anime_sama_api.season import Season, SeasonLangPage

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
def test_eps_unsupported_syntax_still_raises(declaration):
    html = f'<script data-source="bdd">{declaration}</script>'
    with pytest.raises(LinkError):
        parse_page(html)
