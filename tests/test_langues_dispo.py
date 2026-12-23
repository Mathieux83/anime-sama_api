"""``languesDispo``: fetch only the languages a season page declares.

A real season page declares the available languages in a plain
inline script after the bdd script (``var languesDispo =
["vostfr","vf"];`` on the measured DBZ saison 1 page, outside
``<script data-source="bdd">``). ``Season`` fetches one page
first -- the language named by the season URL when it ends with
a language id,
otherwise vostfr -- reads that declaration without executing any
JavaScript, and fetches only the declared languages instead of
probing all nine language ids and tolerating seven 404s. A missing
or unreadable declaration, or a first page answering 404/410, falls
back to the historical full probe. The declaration is untrusted
server data: it is bounded in size, filtered to the known language
ids, and anything else is ignored without crashing.
"""

import json

import httpx
import pytest

from anime_sama_api.link_resolver import parse_page
from anime_sama_api.season import Season

pytest_plugins = ("pytest_asyncio",)

SEASON_URL = "https://example.test/catalogue/test/saison1/"
ALL_LANG_IDS = ["va", "vcn", "vf", "vf1", "vf2", "vj", "vkr", "vqc", "vostfr"]


def make_html(ref="lien:101", langues=None, *, prefix="", extra=""):
    declarations = [
        f"var eps1 = {json.dumps([ref])};",
        'var epsJeton = "fixture-token";',
        "var epsOrdreFinal = true;",
    ]
    # Real structure: languesDispo lives in its own plain inline
    # script after the bdd script, not inside it.
    langues_script = ""
    if langues is not None:
        langues_script = f"<script>\nvar languesDispo = {langues};\n</script>"
    return (
        '<script data-source="bdd">'
        + prefix
        + "".join(declarations)
        + "</script>"
        + extra
        + langues_script
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


def make_client(pages):
    """MockTransport client; *pages* maps a language id to its HTML
    or to a bare status code. Unlisted languages answer 404. Every
    requested language id is recorded, in order."""
    requested = []

    def handler(request):
        language = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        requested.append(language)
        page = pages.get(language)
        if page is None:
            return httpx.Response(404)
        if isinstance(page, int):
            return httpx.Response(page)
        return httpx.Response(200, text=page)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client, requested


@pytest.mark.asyncio
async def test_declared_languages_only_are_fetched():
    # DBZ-like page: two declared languages, seven probes saved.
    declared = json.dumps(["vostfr", "vf"])
    client, requested = make_client(
        {
            "vostfr": make_html("lien:101", declared),
            "vf": make_html("lien:301", declared),
        }
    )
    async with client:
        season = Season(SEASON_URL, name="saison1", series_name="test", client=client)
        episodes = await season.episodes()
        pages = await season.get_all_pages()

    assert requested == ["vostfr", "vf"]
    assert [set(episode.languages) for episode in episodes] == [{"vf", "vostfr"}]
    # Pages keep the canonical LangId order, not the declaration order.
    assert [page.lang_id for page in pages] == ["vf", "vostfr"]


@pytest.mark.asyncio
async def test_missing_langues_dispo_falls_back_to_full_probe():
    client, requested = make_client(
        {
            "vostfr": make_html("lien:101"),
            "vf": make_html("lien:301"),
        }
    )
    async with client:
        pages = await Season(SEASON_URL, client=client).get_all_pages()

    assert requested[0] == "vostfr"
    assert sorted(requested) == sorted(ALL_LANG_IDS)
    assert len(requested) == len(ALL_LANG_IDS)
    assert [page.lang_id for page in pages] == ["vf", "vostfr"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [404, 410])
async def test_first_page_absent_falls_back_to_full_probe(status):
    client, requested = make_client(
        {
            "vostfr": status,
            "vf": make_html("lien:301", json.dumps(["vf"])),
        }
    )
    async with client:
        pages = await Season(SEASON_URL, client=client).get_all_pages()

    assert sorted(requested) == sorted(ALL_LANG_IDS)
    assert len(requested) == len(ALL_LANG_IDS)
    assert [page.lang_id for page in pages] == ["vf"]


@pytest.mark.asyncio
async def test_first_page_without_bdd_falls_back_to_full_probe():
    client, requested = make_client(
        {
            "vostfr": "<html><body>no episode data</body></html>",
            "vf": make_html("lien:301", json.dumps(["vf"])),
        }
    )
    async with client:
        pages = await Season(SEASON_URL, client=client).get_all_pages()

    assert sorted(requested) == sorted(ALL_LANG_IDS)
    assert len(requested) == len(ALL_LANG_IDS)
    assert [page.lang_id for page in pages] == ["vf"]


@pytest.mark.asyncio
async def test_declared_language_answering_404_is_tolerated():
    client, requested = make_client(
        {"vostfr": make_html("lien:101", json.dumps(["vostfr", "vf"]))}
    )
    async with client:
        pages = await Season(SEASON_URL, client=client).get_all_pages()

    assert requested == ["vostfr", "vf"]
    assert [page.lang_id for page in pages] == ["vostfr"]


@pytest.mark.asyncio
async def test_hostile_entries_are_filtered_and_deduplicated():
    declaration = '["vostfr", "xx", "vf", "vf", 42, null, true, ["va"], {"x": 1}]'
    client, requested = make_client(
        {
            "vostfr": make_html("lien:101", declaration),
            "vf": make_html("lien:301", declaration),
            "va": make_html("lien:401", declaration),
        }
    )
    async with client:
        pages = await Season(SEASON_URL, client=client).get_all_pages()

    # Unknown ids, wrong types, nested values and duplicates never
    # reach the network: only the two known declared languages.
    assert requested == ["vostfr", "vf"]
    assert [page.lang_id for page in pages] == ["vf", "vostfr"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "declaration",
    [
        '["xx", "yy"]',  # no known language at all
        "[]",  # empty list
        '"vf"',  # a string, not a list
        "42",  # a number, not a list
        "['vostfr', 'vf']",  # single quotes: not JSON, unreadable
        '["vostfr"].concat(["vf"])',  # computed value, not a literal
        json.dumps(["vostfr", "vf"] + ["xx"] * 5000),  # giant list
    ],
)
async def test_unreadable_langues_dispo_falls_back_to_full_probe(declaration):
    client, requested = make_client(
        {
            "vostfr": make_html("lien:101", declaration),
            "vf": make_html("lien:301", declaration),
        }
    )
    async with client:
        pages = await Season(SEASON_URL, client=client).get_all_pages()

    assert sorted(requested) == sorted(ALL_LANG_IDS)
    assert len(requested) == len(ALL_LANG_IDS)
    assert [page.lang_id for page in pages] == ["vf", "vostfr"]


@pytest.mark.asyncio
async def test_langues_dispo_decoy_in_a_string_is_ignored():
    declared = json.dumps(["vostfr", "vf"])
    decoy = 'var decoy = "var languesDispo = [\\"va\\"];";'
    client, requested = make_client(
        {
            "vostfr": make_html("lien:101", declared, prefix=decoy),
            "vf": make_html("lien:301", declared),
            "va": make_html("lien:401", declared),
        }
    )
    async with client:
        pages = await Season(SEASON_URL, client=client).get_all_pages()

    assert requested == ["vostfr", "vf"]
    assert [page.lang_id for page in pages] == ["vf", "vostfr"]


@pytest.mark.asyncio
async def test_vostfr_flag_mapping_preserved_with_declared_languages():
    # The vostfr page declares only itself but carries the French
    # flag next to the VOSTFR label: it still serves as the missing
    # VF page, with no extra fetch.
    flag = '<img src="https://example.test/flag_fr.png"><span>VOSTFR</span>'
    client, requested = make_client(
        {"vostfr": make_html("lien:101", json.dumps(["vostfr"]), extra=flag)}
    )
    async with client:
        season = Season(SEASON_URL, name="saison1", series_name="test", client=client)
        episodes = await season.episodes()
        pages = await season.get_all_pages()

    assert requested == ["vostfr"]
    assert {page.lang_id for page in pages} == {"vostfr", "vf"}
    assert [set(episode.languages) for episode in episodes] == [{"vf", "vostfr"}]


@pytest.mark.asyncio
async def test_season_url_language_is_fetched_first():
    declared = json.dumps(["vf", "vostfr"])
    client, requested = make_client(
        {
            "vf": make_html("lien:301", declared),
            "vostfr": make_html("lien:101", declared),
        }
    )
    async with client:
        pages = await Season(SEASON_URL + "vf/", client=client).get_all_pages()

    assert requested == ["vf", "vostfr"]
    assert [page.lang_id for page in pages] == ["vf", "vostfr"]


def test_parse_page_reads_langues_dispo():
    data = parse_page(make_html(langues='["vostfr", "xx", "vf", "vf", 42]'))
    assert data.languages == ("vostfr", "vf")


@pytest.mark.parametrize(
    "langues",
    [None, '["xx"]', "[]", '"vf"', "42", json.dumps(["vf"] + ["xx"] * 5000)],
)
def test_parse_page_unreadable_langues_dispo_is_none(langues):
    assert parse_page(make_html(langues=langues)).languages is None


def test_parse_page_langues_dispo_decoys_outside_scripts_ignored():
    # Only executable inline <script> contents are searched: a
    # declaration in visible text, an attribute, an HTML comment,
    # inert template content or a raw-text element is a decoy, as
    # is one inside a string/comment of an inline script.
    decoys = (
        '<p>var languesDispo = ["va"];</p>'
        '<div data-x="var languesDispo = ["va"];"></div>'
        '<!-- var languesDispo = ["va"]; -->'
        '<template><script>var languesDispo = ["va"];</script></template>'
        '<textarea>var languesDispo = ["va"];</textarea>'
        "<script>var s = 'var languesDispo = [\"va\"];';"
        '/* var languesDispo = ["va"]; */</script>'
    )
    data = parse_page(make_html(langues='["vostfr", "vf"]', extra=decoys))
    assert data.languages == ("vostfr", "vf")
    data = parse_page(make_html(extra=decoys))
    assert data.languages is None


def test_parse_page_duplicate_langues_dispo_first_in_document_wins():
    # Deterministic duplicate rule: the first declaration in
    # document order wins, whether it sits in the bdd script or in
    # a plain inline script; later duplicates are ignored.
    bdd_first = (
        '<script data-source="bdd">var eps1 = ["lien:101"];'
        'var epsJeton = "fixture-token";'
        'var languesDispo = ["va"];</script>'
        '<script>var languesDispo = ["vostfr", "vf"];</script>'
    )
    assert parse_page(bdd_first).languages == ("va",)
    inline_first = (
        '<script>var languesDispo = ["vostfr", "vf"];</script>'
        '<script data-source="bdd">var eps1 = ["lien:101"];'
        'var epsJeton = "fixture-token";'
        'var languesDispo = ["va"];</script>'
    )
    assert parse_page(inline_first).languages == ("vostfr", "vf")
