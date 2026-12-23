"""``epsMeta`` / ``lecteursInfos``: filter and rank before resolving.

A real season page declares ``epsMeta`` in the bdd script, next
to the epsN arrays (link id -> [host] or [host, state], state 1/2
= deleted video), and ``lecteursInfos`` (host -> {nom, pub, hd,
mort}) in a separate plain inline script after it, next to
``languesDispo``. Reading that metadata without executing
JavaScript lets banned/deleted/dead
players be dropped and preferred players ranked *before* any
lien.php request, instead of resolving every reference first. The
metadata is untrusted server data: bounded, validated, and a lying
entry can only degrade the ranking -- the resolved URL still goes
through the usual validation and ban check. Absent or unreadable
metadata keeps the historical behaviour.
"""

import json

import httpx
import pytest

from anime_sama_api.link_resolver import parse_page
from anime_sama_api.season import Season

pytest_plugins = ("pytest_asyncio",)

SEASON_URL = "https://example.test/catalogue/test/saison1/vostfr/"


def make_html(players, *, eps_meta=None, infos=None, prefix=""):
    declarations = [
        f"var eps{n} = {json.dumps(values)};"
        for n, values in enumerate(players, start=1)
    ]
    declarations.append('var epsJeton = "fixture-token";')
    declarations.append("var epsOrdreFinal = true;")
    if eps_meta is not None:
        declarations.append(f"var epsMeta = {eps_meta};")
    # Real structure: languesDispo then lecteursInfos in their own
    # plain inline script after the bdd script, not inside it.
    infos_script = '<script>\nvar languesDispo = ["vostfr"];\n'
    if infos is not None:
        infos_script += f"var lecteursInfos = {infos};\n"
    infos_script += "</script>"
    return (
        '<script data-source="bdd">'
        + prefix
        + "".join(declarations)
        + "</script>"
        + infos_script
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


def make_client(html, urls):
    """MockTransport season page + lien.php; records resolved link ids."""
    resolved = []

    def handler(request):
        if request.url.path == "/api/lien.php":
            link = request.url.params["l"]
            resolved.append(link)
            return httpx.Response(200, json={"u": urls[link]})
        return httpx.Response(200, text=html)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client, resolved


async def first_episode(client):
    season = Season(SEASON_URL, name="saison1", series_name="test", client=client)
    episodes = await season.episodes()
    return episodes[0]


# Three players for one episode: uqload, ansembed (Vidmoly), VOE alias.
PLAYERS = [["lien:11"], ["lien:12"], ["lien:13"]]
URLS = {
    "11": "https://uqload.vc/embed-11",
    "12": "https://ansembed.net/embed-12",
    "13": "https://derricknationtop.com/embed-13",
}
EPS_META = json.dumps(
    {"11": ["uqload.vc"], "12": ["ansembed.net"], "13": ["derricknationtop.com"]}
)


@pytest.mark.asyncio
async def test_deleted_links_are_never_resolved():
    meta = json.dumps(
        {
            "11": ["uqload.vc", 2],
            "12": ["ansembed.net", 1],
            "13": ["derricknationtop.com"],
        }
    )
    client, resolved = make_client(make_html(PLAYERS, eps_meta=meta), URLS)
    async with client:
        episode = await first_episode(client)
        urls = [url async for url in episode.aconsume_player(["VOSTFR"])]
    assert urls == [URLS["13"]]
    assert resolved == ["13"]


@pytest.mark.asyncio
async def test_banned_host_is_dropped_without_resolution():
    client, resolved = make_client(make_html(PLAYERS, eps_meta=EPS_META), URLS)
    async with client:
        episode = await first_episode(client)
        urls = [
            url
            async for url in episode.aconsume_player(
                ["VOSTFR"], ban_players=["uqload.vc", "ansembed.net"]
            )
        ]
    assert urls == [URLS["13"]]
    assert resolved == ["13"]


@pytest.mark.asyncio
async def test_prefer_orders_before_resolving_and_stays_lazy():
    client, resolved = make_client(make_html(PLAYERS, eps_meta=EPS_META), URLS)
    async with client:
        episode = await first_episode(client)
        stream = episode.aconsume_player(
            ["VOSTFR"], prefer_players=["derricknationtop.com"]
        )
        first = await anext(stream)
        assert first == URLS["13"]
        # Only the preferred link was resolved to yield the first URL.
        assert resolved == ["13"]
        rest = [url async for url in stream]
    assert rest == [URLS["11"], URLS["12"]]
    assert resolved == ["13", "11", "12"]


@pytest.mark.asyncio
async def test_prefer_falls_back_when_preferred_resolution_fails():
    urls = dict(URLS, **{"13": "not-a-url"})
    client, resolved = make_client(make_html(PLAYERS, eps_meta=EPS_META), urls)
    async with client:
        episode = await first_episode(client)
        got = [
            url
            async for url in episode.aconsume_player(
                ["VOSTFR"], prefer_players=["derricknationtop.com"]
            )
        ]
    assert got == [URLS["11"], URLS["12"]]
    assert resolved == ["13", "11", "12"]


@pytest.mark.asyncio
async def test_absent_eps_meta_keeps_historical_behaviour():
    client, resolved = make_client(make_html(PLAYERS), URLS)
    async with client:
        episode = await first_episode(client)
        urls = [
            url
            async for url in episode.aconsume_player(
                ["VOSTFR"], prefer_players=["derricknationtop.com"]
            )
        ]
    assert urls == [URLS["13"], URLS["11"], URLS["12"]]
    # Without metadata every candidate is resolved before ranking.
    assert sorted(resolved) == ["11", "12", "13"]


@pytest.mark.asyncio
async def test_lying_eps_meta_cannot_smuggle_a_banned_url():
    # epsMeta claims link 11 is uqload; it actually resolves to the
    # banned host, which the post-resolution ban check must drop.
    urls = dict(URLS, **{"11": "https://banned.example/embed-11"})
    client, resolved = make_client(make_html(PLAYERS, eps_meta=EPS_META), urls)
    async with client:
        episode = await first_episode(client)
        got = [
            url
            async for url in episode.aconsume_player(
                ["VOSTFR"], ban_players=["banned.example"]
            )
        ]
    assert got == [URLS["12"], URLS["13"]]
    assert "11" in resolved


def test_parse_page_ignores_eps_meta_decoys_and_bad_entries():
    prefix = (
        'var decoy = "var epsMeta = {\\"11\\":[\\"decoy.example\\",2]};";'
        '/* var epsMeta = {"11":["decoy.example",2]}; */'
    )
    meta = json.dumps(
        {
            "11": ["uqload.vc"],
            "12": ["ansembed.net", 3],  # unknown state: entry ignored
            "13": ["not a host!", 2],  # invalid host: entry ignored
            "99": ["unreferenced.example", 2],  # not in eps arrays
        }
    )
    data = parse_page(make_html(PLAYERS, eps_meta=meta, prefix=prefix))
    assert data.link_meta == {"11": ("uqload.vc", None)}


def test_parse_page_hostile_eps_meta_is_bounded():
    huge = {str(1000 + i): ["uqload.vc"] for i in range(5000)}
    data = parse_page(make_html(PLAYERS, eps_meta=json.dumps(huge)))
    assert data.link_meta == {}
    for bad in ('"text"', "[1,2]", '{"11":"uqload.vc"}', '{"11":[]}', "{"):
        data = parse_page(make_html(PLAYERS, eps_meta=bad))
        assert data.link_meta == {}


def test_sync_consume_orders_before_resolving_and_stays_lazy():
    from typing import cast

    from anime_sama_api.episode import DeferredPlayers, Episode, Languages
    from anime_sama_api.link_resolver import LinkResolver
    from tests.helpers import FakeResolver

    resolver = FakeResolver({f"lien:{link}": url for link, url in URLS.items()})
    players = DeferredPlayers(
        ["lien:11", "lien:12", "lien:13"],
        cast(LinkResolver, resolver),
        {
            "lien:11": ("uqload.vc", 2),  # deleted: never resolved
            "lien:12": ("ansembed.net", None),
            "lien:13": ("derricknationtop.com", None),
        },
    )
    episode = Episode(
        Languages({"vostfr": players}),
        series_name="test",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )
    stream = episode.consume_player(["VOSTFR"], prefer_players=["derricknationtop.com"])
    assert next(stream) == URLS["13"]
    assert resolver.calls == ["lien:13"]
    assert list(stream) == [URLS["12"]]
    assert resolver.calls == ["lien:13", "lien:12"]


INFOS = json.dumps(
    {
        "ansembed.net": {"nom": "Vidmoly", "pub": 1, "hd": True},
        "vidmoly.biz": {"nom": "Vidmoly", "pub": 1, "hd": True},
        "voe.sx": {"nom": "VOE", "pub": 2, "hd": False},
        "derricknationtop.com": {"nom": "VOE", "pub": 2, "hd": False},
        "uqload.vc": {"nom": "Uqload", "pub": 1, "hd": True},
        "sendvid.com": {"nom": "Sendvid", "pub": 0, "hd": False, "mort": True},
    }
)


@pytest.mark.asyncio
async def test_prefer_by_host_name_matches_alias_host():
    # "vidmoly" is the lecteursInfos name of ansembed.net.
    client, resolved = make_client(
        make_html(PLAYERS, eps_meta=EPS_META, infos=INFOS), URLS
    )
    async with client:
        episode = await first_episode(client)
        stream = episode.aconsume_player(["VOSTFR"], prefer_players=[" Vidmoly "])
        assert await anext(stream) == URLS["12"]
        assert resolved == ["12"]
        assert [url async for url in stream] == [URLS["11"], URLS["13"]]


@pytest.mark.asyncio
async def test_prefer_by_canonical_host_matches_alias_host():
    # vidmoly.biz and ansembed.net share the name Vidmoly.
    client, resolved = make_client(
        make_html(PLAYERS, eps_meta=EPS_META, infos=INFOS), URLS
    )
    async with client:
        episode = await first_episode(client)
        urls = [
            url
            async for url in episode.aconsume_player(
                ["VOSTFR"], prefer_players=["vidmoly.biz"]
            )
        ]
    assert urls[0] == URLS["12"]
    assert resolved[0] == "12"


@pytest.mark.asyncio
async def test_ban_by_host_name_drops_alias_domains_without_resolution():
    client, resolved = make_client(
        make_html(PLAYERS, eps_meta=EPS_META, infos=INFOS), URLS
    )
    async with client:
        episode = await first_episode(client)
        urls = [
            url
            async for url in episode.aconsume_player(["VOSTFR"], ban_players=["voe"])
        ]
    assert urls == [URLS["11"], URLS["12"]]
    assert resolved == ["11", "12"]


@pytest.mark.asyncio
async def test_ban_by_one_alias_host_drops_the_whole_name():
    client, resolved = make_client(
        make_html(PLAYERS, eps_meta=EPS_META, infos=INFOS), URLS
    )
    async with client:
        episode = await first_episode(client)
        urls = [
            url
            async for url in episode.aconsume_player(["VOSTFR"], ban_players=["voe.sx"])
        ]
    assert urls == [URLS["11"], URLS["12"]]
    assert "13" not in resolved


@pytest.mark.asyncio
async def test_dead_host_is_dropped_without_resolution():
    players = [["lien:14"], ["lien:11"]]
    meta = json.dumps({"14": ["sendvid.com"], "11": ["uqload.vc"]})
    urls = dict(URLS, **{"14": "https://sendvid.com/embed-14"})
    client, resolved = make_client(make_html(players, eps_meta=meta, infos=INFOS), urls)
    async with client:
        episode = await first_episode(client)
        got = [url async for url in episode.aconsume_player(["VOSTFR"])]
    assert got == [URLS["11"]]
    assert resolved == ["11"]


def test_parse_page_reads_lecteurs_infos_bounded():
    prefix = 'var decoy = "var lecteursInfos = {\\"uqload.vc\\":{\\"mort\\":true}};";'
    infos = json.dumps(
        {
            "ansembed.net": {"nom": "Vidmoly", "pub": 1, "hd": True},
            "sendvid.com": {"nom": "Sendvid", "mort": True},
            "bad host!": {"nom": "Nope", "mort": True},
            "uqload.vc": {"nom": 42, "mort": "yes"},
            "voe.sx": "VOE",
        }
    )
    data = parse_page(make_html(PLAYERS, eps_meta=EPS_META, infos=infos, prefix=prefix))
    assert data.host_infos == {
        "ansembed.net": ("Vidmoly", False),
        "sendvid.com": ("Sendvid", True),
        "uqload.vc": (None, False),
    }
    huge = {f"host{i}.example": {"nom": "X"} for i in range(5000)}
    data = parse_page(make_html(PLAYERS, infos=json.dumps(huge)))
    assert data.host_infos == {}
    for bad in ('"text"', "[1,2]", "{"):
        data = parse_page(make_html(PLAYERS, infos=bad))
        assert data.host_infos == {}


def test_parse_page_lecteurs_infos_decoys_outside_scripts_ignored():
    # Same search perimeter as languesDispo: only executable inline
    # <script> contents; text/attribute/comment/template/raw-text
    # and string/comment decoys never reach the parser.
    decoys = (
        '<p>var lecteursInfos = {"decoy.example": {"mort": true}};</p>'
        '<!-- var lecteursInfos = {"decoy.example": {"mort": true}}; -->'
        "<template><script>var lecteursInfos = "
        '{"decoy.example": {"mort": true}};</script></template>'
        "<script>/* var lecteursInfos = "
        '{"decoy.example": {"mort": true}}; */</script>'
    )
    infos = json.dumps({"ansembed.net": {"nom": "Vidmoly", "mort": False}})
    html = make_html(PLAYERS, eps_meta=EPS_META, infos=infos)
    data = parse_page(html.replace("</script>", "</script>" + decoys, 1))
    assert data.host_infos == {"ansembed.net": ("Vidmoly", False)}
    data = parse_page(make_html(PLAYERS, eps_meta=EPS_META) + decoys)
    assert data.host_infos == {}


def test_parse_page_duplicate_lecteurs_infos_first_in_document_wins():
    # First declaration in document order wins (bdd or inline
    # script); later duplicates are ignored.
    bdd_first = (
        '<script data-source="bdd">var eps1 = ["lien:11"];'
        'var epsJeton = "fixture-token";'
        'var lecteursInfos = {"uqload.vc": {"nom": "First"}};</script>'
        '<script>var lecteursInfos = {"uqload.vc": {"nom": "Second"}};</script>'
    )
    assert parse_page(bdd_first).host_infos == {"uqload.vc": ("First", False)}
