"""Offline season tests for the HTML/API contract."""

import json

import httpx
import pytest

from anime_sama_api.episode import DeferredPlayers
from anime_sama_api.link_resolver import RateLimitedError
from anime_sama_api.season import EpisodeDataUnavailableError, Season, SeasonLangPage
from anime_sama_api.site_http import SiteRequestError
from tests.helpers import make_sleep_recorder

pytest_plugins = ("pytest_asyncio",)


def make_html(players, final_order=True):
    declarations = [
        f"var eps{n} = {json.dumps(values)};"
        for n, values in enumerate(players, start=1)
    ]
    declarations.append('var epsJeton = "fixture-token";')
    if final_order:
        declarations.append("var epsOrdreFinal = true;")
    return (
        '<script data-source="bdd">'
        + "".join(declarations)
        + "</script>"
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "series_name",
    ["one-piece", "le-monde-incroyable-de-gumball", "my-hero-academia"],
)
async def test_episodes(series_name):
    sources = {
        "vf": [["lien:301", "lien:302"]],
        "vostfr": [["lien:101", "lien:102"], ["lien:201", ""]],
    }
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/api/lien.php":
            pytest.fail("Episode listing must not resolve API links")
        language = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        if language in sources:
            return httpx.Response(200, text=make_html(sources[language]))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(
            f"https://example.test/catalogue/{series_name}/saison1/",
            name="saison1",
            series_name=series_name,
            client=client,
        )
        episodes = await season.episodes()
        assert len(episodes) == 2
        assert [e.name for e in episodes] == ["Episode 1", "Episode 2"]
        assert [e.index for e in episodes] == [1, 2]
        assert [e.series_name for e in episodes] == [series_name, series_name]
        assert [e.season_name for e in episodes] == ["saison1", "saison1"]
        assert [set(e.languages) for e in episodes] == [
            {"vf", "vostfr"},
            {"vf", "vostfr"},
        ]
        assert list(episodes[0].languages["vostfr"]) == ["lien:101", "lien:201"]
        assert list(episodes[1].languages["vostfr"]) == ["lien:102"]
        assert list(episodes[0].languages["vf"]) == ["lien:301"]
        assert list(episodes[1].languages["vf"]) == ["lien:302"]
        for episode in episodes:
            for players in episode.languages.values():
                assert isinstance(players, DeferredPlayers)
                assert players.resolver.client is client
                data = players.resolver.data
                assert data is not None
                assert data.token == "fixture-token"
                assert players.resolver.cache == {}

    assert requests
    assert all(r.url.host == "example.test" for r in requests)
    assert not any(
        "episodes.js" in r.url.path or r.url.path == "/api/lien.php" for r in requests
    )


@pytest.mark.asyncio
async def test_episodes_with_inline_player_data():
    primary = ["https://video.test/primary-1", "https://video.test/primary-2"]
    secondary = ["https://video.test/secondary-1", "https://video.test/secondary-2"]
    html = make_html([secondary, primary], final_order=False)
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/vostfr/"):
            return httpx.Response(200, text=html)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        episodes = await Season(
            "https://example.test/catalogue/test/saison1/", client=client
        ).episodes()
    assert [e.name for e in episodes] == ["Episode 1", "Episode 2"]
    assert [list(e.languages["vostfr"]) for e in episodes] == [
        [primary[0], secondary[0]],
        [primary[1], secondary[1]],
    ]
    assert not any(r.url.path == "/api/lien.php" for r in requests)


SEASON_URL = "https://example.test/catalogue/test/saison1/"
VOSTFR_HTML = make_html([["lien:101", "lien:102"]])


def make_vostfr_handler(outcomes):
    """outcomes: responses (or factories) consumed per vostfr hit; other
    languages answer 404."""
    requests = []
    state = {"vostfr_hits": 0}

    def handler(request):
        requests.append(request)
        language = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        if language != "vostfr":
            return httpx.Response(404)
        state["vostfr_hits"] += 1
        outcome = outcomes[min(state["vostfr_hits"] - 1, len(outcomes) - 1)]
        return outcome() if callable(outcome) else outcome

    return handler, requests, state


@pytest.mark.asyncio
async def test_episodes_recovers_after_transient_500_on_language_page():
    delays, fake_sleep = make_sleep_recorder()
    handler, _requests, state = make_vostfr_handler(
        [
            httpx.Response(500, text="server error"),
            httpx.Response(500, text="server error"),
            httpx.Response(200, text=VOSTFR_HTML),
        ]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        episodes = await Season(SEASON_URL, client=client, sleep=fake_sleep).episodes()

    assert [e.name for e in episodes] == ["Episode 1", "Episode 2"]
    # The seam retried the language page: 500, 500, then 200.
    assert state["vostfr_hits"] == 3
    assert delays == [0.5, 1.0]


@pytest.mark.asyncio
async def test_episodes_recovers_after_429_with_retry_after():
    delays, fake_sleep = make_sleep_recorder()
    handler, _requests, state = make_vostfr_handler(
        [
            httpx.Response(429, headers={"Retry-After": "1"}, text="slow down"),
            httpx.Response(200, text=VOSTFR_HTML),
        ]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        episodes = await Season(SEASON_URL, client=client, sleep=fake_sleep).episodes()

    assert [e.name for e in episodes] == ["Episode 1", "Episode 2"]
    assert state["vostfr_hits"] == 2
    assert delays == [1.0]


@pytest.mark.asyncio
async def test_persistent_429_raises_rate_limited_naming_retry_after():
    delays, fake_sleep = make_sleep_recorder()
    handler, _requests, state = make_vostfr_handler(
        [httpx.Response(429, headers={"Retry-After": "7"}, text="slow down")]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RateLimitedError, match="7"):
            await Season(SEASON_URL, client=client, sleep=fake_sleep).episodes()

    # The seam retried 3 times before Season raised RateLimitedError.
    assert state["vostfr_hits"] == 3
    assert delays == [7.0, 7.0]


@pytest.mark.asyncio
async def test_language_page_403_raises_site_request_error():
    _delays, fake_sleep = make_sleep_recorder()
    handler, _requests, state = make_vostfr_handler(
        [httpx.Response(403, text="forbidden")]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError, match="403"):
            await Season(SEASON_URL, client=client, sleep=fake_sleep).episodes()

    assert state["vostfr_hits"] == 1


@pytest.mark.asyncio
async def test_language_page_410_is_skipped_like_404():
    # 410 Gone = language definitively absent, like 404: it must not
    # kill the season when another language page is usable (403 stays
    # fatal, see the test above).
    def handler(request):
        language = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        if language == "vostfr":
            return httpx.Response(200, text=VOSTFR_HTML)
        if language == "vf":
            return httpx.Response(410, text="gone")
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        episodes = await Season(SEASON_URL, client=client).episodes()

    assert [e.name for e in episodes] == ["Episode 1", "Episode 2"]
    assert [set(e.languages) for e in episodes] == [{"vostfr"}, {"vostfr"}]


@pytest.mark.asyncio
async def test_language_page_residual_redirect_raises_site_request_error():
    _delays, fake_sleep = make_sleep_recorder()
    handler, _requests, state = make_vostfr_handler(
        [
            httpx.Response(
                300,
                headers={"Location": "https://example.test/moved/"},
                text="redirect-body",
            )
        ]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError, match="300"):
            await Season(SEASON_URL, client=client, sleep=fake_sleep).episodes()

    assert state["vostfr_hits"] == 1


@pytest.mark.asyncio
async def test_season_owned_client_has_user_agent_and_closes():
    season = Season(SEASON_URL)
    assert season.client.headers["user-agent"].startswith("anime-sama-cli-api/")
    async with season:
        assert not season.client.is_closed
    assert season.client.is_closed


@pytest.mark.asyncio
async def test_season_does_not_close_injected_client():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    ) as client:
        season = Season(SEASON_URL, client=client)
        await season.aclose()
        assert not client.is_closed


def make_html_with_names_script(calls: str) -> str:
    return (
        '<script data-source="bdd">var eps1 = ["lien:101", "lien:102"];'
        'var epsJeton = "fixture-token";var epsOrdreFinal = true;</script>'
        f"<script>resetListe();\n\t{calls}\n}}</script>"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("calls", "fragment"),
    [
        ("fonctionInconnue(1, 2);", "fonctionInconnue"),
        ("creerListe(1, deux);", "creerListe"),
        ("creerListe(1,, 2);", "creerListe"),
        ("creerListe('un', 2);", "creerListe"),
        ("newSP();", "newSP"),
        ("newSPF();", "newSPF"),
        ("newSPF(3);", "newSPF"),
        ("newSPF(['Film']);", "newSPF"),
        ("newSPF('  ');", "newSPF"),
        ("newSP([1, 2]);", "newSP"),
        ("newSP((1, 2));", "newSP"),
        ("newSP(True);", "newSP"),
        ("newSP(1.5);", "newSP"),
        ("newSP(-1);", "newSP"),
        ("newSP('');", "newSP"),
        ("creerListe(1e999, 2);", "creerListe"),
        ("creerListe(1.5, 2);", "creerListe"),
        ("creerListe(True, 2);", "creerListe"),
        ("creerListe([1], 2);", "creerListe"),
        ("creerListe(-1, 2);", "creerListe"),
        ("creerListe(3, 1);", "creerListe"),
        ("finirListe('un');", "finirListe"),
        ("finirListe(1.5);", "finirListe"),
        ("finirListe(-1);", "finirListe"),
        ("finirListe(True);", "finirListe"),
    ],
)
async def test_unknown_or_malformed_episode_name_format_raises_business_error(
    calls, fragment
):
    handler, _requests, _state = make_vostfr_handler(
        [httpx.Response(200, text=make_html_with_names_script(calls))]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(EpisodeDataUnavailableError) as excinfo:
            await Season(SEASON_URL, client=client).episodes()

    message = str(excinfo.value)
    assert fragment in message
    assert SEASON_URL + "vostfr/" in message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("calls", "expected"),
    [
        ("creerListe(1, 1);newSPF('Film');", ["Episode 1", "Film"]),
        ("newSP('OVA');finirListe(1);", ["Episode OVA", "Episode 1"]),
        ("newSP(3);finirListe(1);", ["Episode 3", "Episode 1"]),
    ],
)
async def test_special_episode_names_are_kept(calls, expected):
    handler, _requests, _state = make_vostfr_handler(
        [httpx.Response(200, text=make_html_with_names_script(calls))]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        episodes = await Season(SEASON_URL, client=client).episodes()

    assert [e.name for e in episodes] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("calls", "expected"),
    [
        ("creerListe(2.0, 3.0);", ["Episode 2", "Episode 3"]),
        ("creerListe('1', '2');", ["Episode 1", "Episode 2"]),
    ],
)
async def test_episode_number_leniencies_are_kept(calls, expected):
    handler, _requests, _state = make_vostfr_handler(
        [httpx.Response(200, text=make_html_with_names_script(calls))]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        episodes = await Season(SEASON_URL, client=client).episodes()

    assert [e.name for e in episodes] == expected


@pytest.mark.asyncio
async def test_creer_liste_range_is_capped_at_episode_count():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    ) as client:
        season = Season(SEASON_URL, name="saison1", series_name="test", client=client)
        page = SeasonLangPage(
            lang_id="vostfr",
            html=make_html_with_names_script("creerListe(1, 999999999);finirListe(3);"),
        )
        names = season._get_episodes_names(
            page, number_of_episodes=2, number_of_episodes_max=2
        )

    assert names == ["Episode 1", "Episode 2"]


@pytest.mark.asyncio
async def test_episode_format_error_url_tolerates_missing_trailing_slash():
    handler, _requests, _state = make_vostfr_handler(
        [httpx.Response(200, text=make_html_with_names_script("newSPF(3);"))]
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(EpisodeDataUnavailableError) as excinfo:
            await Season(
                "https://example.test/catalogue/test/saison1",
                name="saison1",
                series_name="test",
                client=client,
            ).episodes()

    assert "https://example.test/catalogue/test/saison1/vostfr/" in str(excinfo.value)


@pytest.mark.asyncio
async def test_episodes_without_pages_raise_clear_error():
    class EmptySeason(Season):
        async def get_all_pages(self):
            return []

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    ) as client:
        with pytest.raises(
            EpisodeDataUnavailableError, match="Could not retrieve episode data"
        ):
            await EmptySeason(
                "https://example.test/catalogue/test/saison1/", client=client
            ).episodes()
