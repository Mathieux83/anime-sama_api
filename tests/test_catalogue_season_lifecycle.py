"""Catalogue/Season lifecycle: identity, URL adoption, cache, shared client.

Identity (``__eq__``/``__hash__``) must survive URL adoption and later
mutation, equivalent origin spellings must compare equal, and a redirect
to another series must never be adopted. Season language batches adopt
a moved URL only on concordant, usable pages. Page/episode fetching is
single-flight and cached until refresh, a failed refresh replaces stale
cache, and closing the owning client surfaces as a typed site error
instead of a raw ``RuntimeError``. Link resolution is single-flight
with an atomic load commit.
"""

import asyncio
import json

import httpx
import pytest

from anime_sama_api import AnimeSama, SiteRequestError, site_http
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.link_resolver import LinkError, LinkResolver, parse_page
from anime_sama_api.season import EpisodeDataUnavailableError, Season
from anime_sama_api.site_http import get_with_retries
from tests.helpers import make_sleep_recorder, recording_client

pytest_plugins = ("pytest_asyncio",)


# --- Catalogue identity vs redirect adoption. ---
CATALOGUE_HTML = '<script>panneauAnime("Saison 1", "saison1/vostfr");</script>'
ALPHA_URL = "https://example.test/catalogue/alpha/"
OTHER_URL = "https://example.test/catalogue/other/"


def redirecting_client(location: str):
    def handler(request):
        if str(request.url) == location:
            return httpx.Response(200, text=CATALOGUE_HTML)
        return httpx.Response(302, headers={"Location": location})

    return recording_client(handler)


@pytest.mark.parametrize(
    "location",
    [
        # Same origin, another series.
        OTHER_URL,
        # Origin and path both move: still another series.
        "https://new.example.test/catalogue/other/",
        # Reshaped path under the same series slug.
        "https://example.test/catalogue/alpha/film/",
    ],
)
@pytest.mark.asyncio
async def test_redirect_to_a_different_catalogue_path_is_not_adopted(location):
    _delays, fake_sleep = make_sleep_recorder()
    client, requested = redirecting_client(location)
    async with client:
        catalogue = Catalogue(ALPHA_URL, name="Alpha", client=client, sleep=fake_sleep)
        members = {catalogue}
        before = hash(catalogue)
        seasons = await catalogue.seasons()

    # The page is used as fetched, but identity and season resolution
    # stay on the requested catalogue.
    assert requested == [ALPHA_URL, location]
    assert catalogue.url == ALPHA_URL
    assert catalogue.site_url == "https://example.test/"
    assert [season.url for season in seasons] == [ALPHA_URL + "saison1/"]
    assert hash(catalogue) == before
    assert catalogue in members
    assert catalogue == Catalogue(ALPHA_URL, name="Twin")
    assert catalogue != Catalogue(OTHER_URL, name="Other")


@pytest.mark.parametrize(
    ("start_url", "location"),
    [
        # Domain migration, identical catalogue path.
        (ALPHA_URL, "https://new.example.test/catalogue/alpha/"),
        # Scheme upgrade on the same host, identical path.
        ("http://example.test/catalogue/alpha/", ALPHA_URL),
    ],
)
@pytest.mark.asyncio
async def test_legitimate_origin_migration_is_still_adopted(start_url, location):
    _delays, fake_sleep = make_sleep_recorder()
    client, requested = redirecting_client(location)
    async with client:
        catalogue = Catalogue(start_url, name="Alpha", client=client, sleep=fake_sleep)
        members = {catalogue}
        before = hash(catalogue)
        seasons = await catalogue.seasons()

    assert requested == [start_url, location]
    assert catalogue.url == location
    assert [season.url for season in seasons] == [location + "saison1/"]
    # Adoption moves the fetch URL, never the identity: hash, set
    # membership and equality with a twin built at the original URL
    # all survive the migration.
    assert hash(catalogue) == before
    assert catalogue in members
    twin = Catalogue(start_url, name="Twin")
    assert catalogue == twin
    assert hash(catalogue) == hash(twin)
    assert len({catalogue, twin}) == 1
    assert {catalogue: "found"}[twin] == "found"


def test_identity_ignores_later_url_mutation():
    catalogue = Catalogue(ALPHA_URL, name="Alpha")
    members = {catalogue}
    before = hash(catalogue)

    catalogue.url = OTHER_URL

    assert hash(catalogue) == before
    assert catalogue in members
    assert catalogue == Catalogue(ALPHA_URL)
    assert catalogue != Catalogue(OTHER_URL)


# --- Season identity and canonical-origin adoption. ---
CATALOGUE_HTML_CANONICAL_ORIGIN = (
    '<script>panneauAnime("Saison 1", "saison1/vostfr");</script>'
)
CATALOGUE_URL = "https://example.test/catalogue/alpha/"
SEASON_URL = "https://example.test/catalogue/alpha/saison1/"


def make_html(ref: str) -> str:
    declarations = [
        f"var eps1 = {json.dumps([ref])};",
        'var epsJeton = "fixture-token";',
        "var epsOrdreFinal = true;",
    ]
    return (
        '<script data-source="bdd">'
        + "".join(declarations)
        + "</script>"
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


def redirect(location: str) -> httpx.Response:
    return httpx.Response(302, headers={"Location": location})


# --- Identity: immutable construction URL, mirroring Catalogue ---


@pytest.mark.asyncio
async def test_season_identity_survives_origin_adoption():
    moved = "https://new.example.test/catalogue/alpha/saison1/"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SEASON_URL + "vostfr/":
            return redirect(moved + "vostfr/")
        if url == moved + "vostfr/":
            return httpx.Response(200, text=make_html("lien:101"))
        if url == SEASON_URL + "vf/":
            return httpx.Response(200, text=make_html("lien:301"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        members = {season}
        before = hash(season)
        await season.episodes()

    assert season.url == moved
    assert season.site_url == "https://new.example.test/"
    # Adoption moves the fetch URL, never the identity.
    assert hash(season) == before
    assert season in members
    twin = Season(SEASON_URL, name="Twin")
    assert season == twin
    assert hash(season) == hash(twin)
    assert len({season, twin}) == 1
    assert {season: "found"}[twin] == "found"
    assert season != Season(moved, name="Moved")


@pytest.mark.asyncio
async def test_season_identity_survives_concordant_path_adoption():
    other = "https://example.test/catalogue/other/saison9/"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url in (SEASON_URL + "vf/", SEASON_URL + "vostfr/"):
            return redirect(other + url.removeprefix(SEASON_URL))
        if url in (other + "vf/", other + "vostfr/"):
            return httpx.Response(200, text=make_html("lien:901"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        members = {season}
        before = hash(season)
        await season.episodes()

    assert season.url == other
    assert hash(season) == before
    assert season in members
    assert season == Season(SEASON_URL)
    assert {season: "found"}[Season(SEASON_URL)] == "found"
    assert season != Season(other)


def test_season_identity_ignores_later_url_mutation():
    season = Season(SEASON_URL)
    members = {season}
    before = hash(season)

    season.url = "https://example.test/catalogue/other/saison9/"

    assert hash(season) == before
    assert season in members
    assert season == Season(SEASON_URL)
    assert season != Season(season.url)


# --- Twins: equivalent origin spellings are one identity ---

EQUIVALENT_SPELLINGS = [
    # Case, trailing root dot and explicit default port, combined.
    ("https://EXAMPLE.test./catalogue/alpha/", CATALOGUE_URL),
    ("https://example.test:443/catalogue/alpha/", CATALOGUE_URL),
    ("HTTPS://EXAMPLE.TEST.:443/catalogue/alpha/", CATALOGUE_URL),
    (
        "http://EXAMPLE.test.:80/catalogue/alpha/",
        "http://example.test/catalogue/alpha/",
    ),
    # A non-default port is part of the origin and is kept.
    (
        "https://EXAMPLE.test.:8443/catalogue/alpha/",
        "https://example.test:8443/catalogue/alpha/",
    ),
    # IPv6 canonicalises compressed.
    (
        "https://[0:0:0:0:0:0:0:1]:443/catalogue/alpha/",
        "https://[::1]/catalogue/alpha/",
    ),
]


@pytest.mark.parametrize(("spelling", "canonical"), EQUIVALENT_SPELLINGS)
def test_catalogue_twins_with_equivalent_origins_are_equal(spelling, canonical):
    catalogue = Catalogue(spelling)
    twin = Catalogue(canonical)

    assert catalogue.url == canonical
    assert catalogue.site_url == canonical.removesuffix("catalogue/alpha/")
    assert catalogue == twin
    assert hash(catalogue) == hash(twin)
    assert len({catalogue, twin}) == 1
    assert {catalogue: "found"}[twin] == "found"


@pytest.mark.parametrize(("spelling", "canonical"), EQUIVALENT_SPELLINGS)
def test_season_twins_with_equivalent_origins_are_equal(spelling, canonical):
    season = Season(spelling + "saison1/")
    twin = Season(canonical + "saison1/")

    assert season.url == canonical + "saison1/"
    assert season.site_url == canonical.removesuffix("catalogue/alpha/")
    assert season == twin
    assert hash(season) == hash(twin)
    assert len({season, twin}) == 1
    assert {season: "found"}[twin] == "found"


def test_a_non_default_port_is_a_different_origin():
    assert Catalogue(CATALOGUE_URL) != Catalogue(
        "https://example.test:8443/catalogue/alpha/"
    )
    assert Season(SEASON_URL) != Season(
        "https://example.test:8443/catalogue/alpha/saison1/"
    )
    assert Catalogue(CATALOGUE_URL) != Catalogue("http://example.test/catalogue/alpha/")


@pytest.mark.parametrize(
    "url",
    [
        "https://.../catalogue/alpha/",
        "https://exa_mple.test/catalogue/alpha/",
        "https://127.1/catalogue/alpha/",
        "https://example.test../catalogue/alpha/",
    ],
)
def test_an_invalid_host_is_still_rejected(url):
    with pytest.raises(ValueError, match="Invalid Catalogue URL"):
        Catalogue(url)
    with pytest.raises(ValueError, match="Invalid Season URL"):
        Season(url + "saison1/")


# --- Adoption: equivalent spellings are not an origin change ---


@pytest.mark.asyncio
async def test_catalogue_equivalent_spelling_redirect_is_not_a_move():
    location = "https://example.test./catalogue/alpha/"

    def handler(request):
        if str(request.url) == location:
            return httpx.Response(200, text=CATALOGUE_HTML_CANONICAL_ORIGIN)
        return redirect(location)

    _delays, fake_sleep = make_sleep_recorder()
    client, requested = recording_client(handler)
    async with client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        seasons = await catalogue.seasons()

    assert requested == [CATALOGUE_URL, location]
    # Same canonical origin, same path: nothing to adopt, the URL
    # keeps its canonical spelling.
    assert catalogue.url == CATALOGUE_URL
    assert catalogue.site_url == "https://example.test/"
    assert [season.url for season in seasons] == [CATALOGUE_URL + "saison1/"]


@pytest.mark.asyncio
async def test_season_equivalent_spelling_redirect_is_not_a_move():
    location = "https://example.test./catalogue/alpha/saison1/vostfr/"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SEASON_URL + "vostfr/":
            return redirect(location)
        if url == location:
            return httpx.Response(200, text=make_html("lien:101"))
        if url == SEASON_URL + "vf/":
            return httpx.Response(200, text=make_html("lien:301"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        await season.episodes()

    assert season.url == SEASON_URL
    assert season.site_url == "https://example.test/"


@pytest.mark.asyncio
async def test_season_votes_with_equivalent_spellings_agree_on_origin_move():
    # One language lands on new.test., the other on new.test: the
    # same canonical origin, so the votes agree instead of
    # cancelling each other out.
    dotted = "https://new.example.test./catalogue/alpha/saison1/"
    plain = "https://new.example.test/catalogue/alpha/saison1/"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SEASON_URL + "vf/":
            return redirect(dotted + "vf/")
        if url == SEASON_URL + "vostfr/":
            return redirect(plain + "vostfr/")
        if url in (dotted + "vf/", plain + "vostfr/"):
            return httpx.Response(200, text=make_html("lien:101"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        await season.episodes()

    assert season.url == plain
    assert season.site_url == "https://new.example.test/"


@pytest.mark.asyncio
async def test_season_votes_with_equivalent_spellings_agree_on_path_move():
    # Concordant path change, spelled with and without the root
    # dot: two votes for one canonical candidate.
    dotted = "https://new.example.test./catalogue/other/saison9/"
    plain = "https://new.example.test/catalogue/other/saison9/"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SEASON_URL + "vf/":
            return redirect(dotted + "vf/")
        if url == SEASON_URL + "vostfr/":
            return redirect(plain + "vostfr/")
        if url in (dotted + "vf/", plain + "vostfr/"):
            return httpx.Response(200, text=make_html("lien:901"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        members = {season}
        await season.episodes()

    assert season.url == plain
    assert season.site_url == "https://new.example.test/"
    assert season in members
    assert season == Season(SEASON_URL)


# --- Another series/path is still refused ---


@pytest.mark.parametrize(
    "location",
    [
        # Another series on an equivalent spelling of the same origin.
        "https://example.test./catalogue/other/",
        # Another series on a new origin.
        "https://new.example.test/catalogue/other/",
        # An invalid host is never adopted.
        "https://exa_mple.test/catalogue/alpha/",
    ],
)
@pytest.mark.asyncio
async def test_catalogue_refuses_another_series_or_invalid_host(location):
    def handler(request):
        if str(request.url) == location:
            return httpx.Response(200, text=CATALOGUE_HTML_CANONICAL_ORIGIN)
        return redirect(location)

    _delays, fake_sleep = make_sleep_recorder()
    client, _requested = recording_client(handler)
    async with client:
        catalogue = Catalogue(CATALOGUE_URL, client=client, sleep=fake_sleep)
        seasons = await catalogue.seasons()

    assert catalogue.url == CATALOGUE_URL
    assert catalogue.site_url == "https://example.test/"
    assert [season.url for season in seasons] == [CATALOGUE_URL + "saison1/"]


@pytest.mark.parametrize(
    "location",
    [
        # One language, another series, equivalent origin spelling.
        "https://example.test./catalogue/other/saison9/vostfr/",
        # One language, origin and path both move.
        "https://new.example.test./catalogue/other/saison9/vostfr/",
    ],
)
@pytest.mark.asyncio
async def test_season_single_vote_refuses_another_series(location):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SEASON_URL + "vostfr/":
            return redirect(location)
        if url == location:
            return httpx.Response(200, text=make_html("lien:901"))
        if url == SEASON_URL + "vf/":
            return httpx.Response(200, text=make_html("lien:301"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        await season.episodes()

    assert season.url == SEASON_URL
    assert season.site_url == "https://example.test/"


# --- Season URL adoption must not contaminate the language batch. ---
SEASON_URL_LANGUAGE_BATCH = "https://example.test/catalogue/alpha/saison1/"
OTHER_URL_LANGUAGE_BATCH = "https://example.test/catalogue/other/saison9/"
THIRD_URL = "https://example.test/catalogue/third/saison2/"
NEW_SEASON_URL = "https://new.example.test/catalogue/alpha/saison1/"
LANG_IDS = ["va", "vcn", "vf", "vf1", "vf2", "vj", "vkr", "vqc", "vostfr"]


def make_html_language_batch(ref: str) -> str:
    declarations = [
        f"var eps1 = {json.dumps([ref])};",
        'var epsJeton = "fixture-token";',
        "var epsOrdreFinal = true;",
    ]
    return (
        '<script data-source="bdd">'
        + "".join(declarations)
        + "</script>"
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


def redirect_language_batch(location: str) -> httpx.Response:
    return httpx.Response(302, headers={"Location": location})


class GatedTransport(httpx.AsyncBaseTransport):
    """Hold the queued original pages until the ``va`` redirect
    target has been requested, so the redirected language provably
    completes before the queued languages build their URLs (the
    timing that used to contaminate them). The vostfr page is
    fetched first, alone, to read ``languesDispo``; this fixture
    declares none, so the other eight ids are probed with bounded
    concurrency and vj/vkr/vqc queue behind the bound."""

    def __init__(self, handler):
        self.handler = handler
        self.requests: list[str] = []
        self.redirected = asyncio.Event()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        if url == OTHER_URL_LANGUAGE_BATCH + "va/":
            self.redirected.set()
        elif url in {
            SEASON_URL_LANGUAGE_BATCH + lang_id + "/"
            for lang_id in ("vj", "vkr", "vqc")
        }:
            await self.redirected.wait()
        response = self.handler(request)
        response.request = request
        return response


@pytest.mark.asyncio
async def test_single_language_redirect_contaminates_no_other_language():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SEASON_URL_LANGUAGE_BATCH + "va/":
            return redirect_language_batch(OTHER_URL_LANGUAGE_BATCH + "va/")
        if url == OTHER_URL_LANGUAGE_BATCH + "va/":
            return httpx.Response(200, text=make_html_language_batch("lien:901"))
        if url == SEASON_URL_LANGUAGE_BATCH + "vf/":
            return httpx.Response(200, text=make_html_language_batch("lien:301"))
        if url == SEASON_URL_LANGUAGE_BATCH + "vostfr/":
            return httpx.Response(200, text=make_html_language_batch("lien:101"))
        if url.startswith(OTHER_URL_LANGUAGE_BATCH):
            # Contamination bait: another series answering every
            # language it is wrongly asked for.
            return httpx.Response(200, text=make_html_language_batch("lien:999"))
        return httpx.Response(404)

    transport = GatedTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        season = Season(SEASON_URL_LANGUAGE_BATCH, client=client)
        episodes = await season.episodes()

    # Only the redirected language itself ever requests the other
    # series; every other language is asked on the frozen base.
    assert [
        u for u in transport.requests if u.startswith(OTHER_URL_LANGUAGE_BATCH)
    ] == [OTHER_URL_LANGUAGE_BATCH + "va/"]
    assert {
        u for u in transport.requests if u.startswith(SEASON_URL_LANGUAGE_BATCH)
    } == {SEASON_URL_LANGUAGE_BATCH + lang_id + "/" for lang_id in LANG_IDS}
    # A lone path change is not adopted as the season URL.
    assert season.url == SEASON_URL_LANGUAGE_BATCH
    assert season.site_url == "https://example.test/"
    assert set(episodes[0].languages) == {"va", "vf", "vostfr"}
    assert list(episodes[0].languages["vf"]) == ["lien:301"]
    assert list(episodes[0].languages["vostfr"]) == ["lien:101"]


@pytest.mark.asyncio
async def test_legitimate_origin_change_is_still_adopted():
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requests.append(url)
        if url == SEASON_URL_LANGUAGE_BATCH + "vostfr/":
            return redirect_language_batch(NEW_SEASON_URL + "vostfr/")
        if url == NEW_SEASON_URL + "vostfr/":
            return httpx.Response(200, text=make_html_language_batch("lien:101"))
        if url == SEASON_URL_LANGUAGE_BATCH + "vf/":
            return httpx.Response(200, text=make_html_language_batch("lien:301"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL_LANGUAGE_BATCH, client=client)
        episodes = await season.episodes()

    # The batch itself never leaves the frozen base, even though the
    # origin move is adopted once the batch is done.
    assert [u for u in requests if u.startswith(NEW_SEASON_URL)] == [
        NEW_SEASON_URL + "vostfr/"
    ]
    assert season.url == NEW_SEASON_URL
    assert season.site_url == "https://new.example.test/"
    assert set(episodes[0].languages) == {"vf", "vostfr"}


@pytest.mark.asyncio
async def test_concordant_candidates_adopt_a_path_change():
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requests.append(url)
        if url in (
            SEASON_URL_LANGUAGE_BATCH + "vf/",
            SEASON_URL_LANGUAGE_BATCH + "vostfr/",
        ):
            lang_id = url.removeprefix(SEASON_URL_LANGUAGE_BATCH)
            return redirect_language_batch(OTHER_URL_LANGUAGE_BATCH + lang_id)
        if url in (
            OTHER_URL_LANGUAGE_BATCH + "vf/",
            OTHER_URL_LANGUAGE_BATCH + "vostfr/",
        ):
            return httpx.Response(200, text=make_html_language_batch("lien:901"))
        if url.startswith(OTHER_URL_LANGUAGE_BATCH):
            return httpx.Response(200, text=make_html_language_batch("lien:999"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL_LANGUAGE_BATCH, client=client)
        episodes = await season.episodes()

    assert {u for u in requests if u.startswith(OTHER_URL_LANGUAGE_BATCH)} == {
        OTHER_URL_LANGUAGE_BATCH + "vf/",
        OTHER_URL_LANGUAGE_BATCH + "vostfr/",
    }
    # Two languages agreeing on the same new parent path is a real
    # move, adopted after the batch.
    assert season.url == OTHER_URL_LANGUAGE_BATCH
    assert set(episodes[0].languages) == {"vf", "vostfr"}


@pytest.mark.asyncio
async def test_conflicting_candidates_adopt_nothing():
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requests.append(url)
        if url == SEASON_URL_LANGUAGE_BATCH + "va/":
            return httpx.Response(200, text=make_html_language_batch("lien:201"))
        if url == SEASON_URL_LANGUAGE_BATCH + "vf/":
            return redirect_language_batch(OTHER_URL_LANGUAGE_BATCH + "vf/")
        if url == SEASON_URL_LANGUAGE_BATCH + "vostfr/":
            return redirect_language_batch(THIRD_URL + "vostfr/")
        if url in (OTHER_URL_LANGUAGE_BATCH + "vf/", THIRD_URL + "vostfr/"):
            return httpx.Response(200, text=make_html_language_batch("lien:901"))
        if url.startswith((OTHER_URL_LANGUAGE_BATCH, THIRD_URL)):
            return httpx.Response(200, text=make_html_language_batch("lien:999"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL_LANGUAGE_BATCH, client=client)
        await season.episodes()

    assert [u for u in requests if u.startswith(OTHER_URL_LANGUAGE_BATCH)] == [
        OTHER_URL_LANGUAGE_BATCH + "vf/"
    ]
    assert [u for u in requests if u.startswith(THIRD_URL)] == [THIRD_URL + "vostfr/"]
    assert season.url == SEASON_URL_LANGUAGE_BATCH
    assert season.site_url == "https://example.test/"


@pytest.mark.asyncio
async def test_origin_and_path_change_from_one_language_is_not_adopted():
    moved = "https://new.example.test/catalogue/other/saison9/"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SEASON_URL_LANGUAGE_BATCH + "vostfr/":
            return redirect_language_batch(moved + "vostfr/")
        if url == moved + "vostfr/":
            return httpx.Response(200, text=make_html_language_batch("lien:901"))
        if url == SEASON_URL_LANGUAGE_BATCH + "vf/":
            return httpx.Response(200, text=make_html_language_batch("lien:301"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL_LANGUAGE_BATCH, client=client)
        await season.episodes()

    # Only a pure origin change (identical parent path) is adopted
    # from a single language; origin + path needs concordance.
    assert season.url == SEASON_URL_LANGUAGE_BATCH
    assert season.site_url == "https://example.test/"


# --- Season URL adoption committed before parsing. ---
SEASON_URL_UNUSABLE_PAGES = "https://example.test/catalogue/alpha/saison1/"
OTHER_URL_UNUSABLE_PAGES = "https://example.test/catalogue/other/saison9/"
NEW_SEASON_URL_UNUSABLE_PAGES = "https://new.example.test/catalogue/alpha/saison1/"
UNUSABLE = "<html><body>no episode data here</body></html>"


def make_html_unusable_pages(ref: str) -> str:
    declarations = [
        f"var eps1 = {json.dumps([ref])};",
        'var epsJeton = "fixture-token";',
        "var epsOrdreFinal = true;",
    ]
    return (
        '<script data-source="bdd">'
        + "".join(declarations)
        + "</script>"
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


def redirect_unusable_pages(location: str) -> httpx.Response:
    return httpx.Response(302, headers={"Location": location})


@pytest.mark.asyncio
async def test_unusable_redirected_pages_adopt_nothing_on_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url in (
            SEASON_URL_UNUSABLE_PAGES + "vf/",
            SEASON_URL_UNUSABLE_PAGES + "vostfr/",
        ):
            return redirect_unusable_pages(
                OTHER_URL_UNUSABLE_PAGES + url.removeprefix(SEASON_URL_UNUSABLE_PAGES)
            )
        if url in (
            OTHER_URL_UNUSABLE_PAGES + "vf/",
            OTHER_URL_UNUSABLE_PAGES + "vostfr/",
        ):
            return httpx.Response(200, text=UNUSABLE)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL_UNUSABLE_PAGES, client=client)
        with pytest.raises(
            EpisodeDataUnavailableError, match="No page with usable bdd data"
        ):
            await season.episodes()

    # A failed batch adopts nothing: the season still points at the
    # original series, not at the redirected one.
    assert season.url == SEASON_URL_UNUSABLE_PAGES
    assert season.site_url == "https://example.test/"


@pytest.mark.asyncio
async def test_unusable_page_does_not_complete_concordance():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SEASON_URL_UNUSABLE_PAGES + "va/":
            return httpx.Response(200, text=make_html_unusable_pages("lien:201"))
        if url in (
            SEASON_URL_UNUSABLE_PAGES + "vf/",
            SEASON_URL_UNUSABLE_PAGES + "vostfr/",
        ):
            return redirect_unusable_pages(
                OTHER_URL_UNUSABLE_PAGES + url.removeprefix(SEASON_URL_UNUSABLE_PAGES)
            )
        if url == OTHER_URL_UNUSABLE_PAGES + "vf/":
            return httpx.Response(200, text=make_html_unusable_pages("lien:901"))
        if url == OTHER_URL_UNUSABLE_PAGES + "vostfr/":
            return httpx.Response(200, text=UNUSABLE)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL_UNUSABLE_PAGES, client=client)
        episodes = await season.episodes()

    # Only one usable page votes for the path change; the unusable
    # redirected page cannot supply the second concordant vote.
    assert season.url == SEASON_URL_UNUSABLE_PAGES
    assert season.site_url == "https://example.test/"
    assert set(episodes[0].languages) == {"va", "vf"}


@pytest.mark.asyncio
async def test_legitimate_adoption_from_usable_pages_is_preserved():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url in (
            SEASON_URL_UNUSABLE_PAGES + "vf/",
            SEASON_URL_UNUSABLE_PAGES + "vostfr/",
        ):
            return redirect_unusable_pages(
                OTHER_URL_UNUSABLE_PAGES + url.removeprefix(SEASON_URL_UNUSABLE_PAGES)
            )
        if url in (
            OTHER_URL_UNUSABLE_PAGES + "vf/",
            OTHER_URL_UNUSABLE_PAGES + "vostfr/",
        ):
            return httpx.Response(200, text=make_html_unusable_pages("lien:901"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL_UNUSABLE_PAGES, client=client)
        episodes = await season.episodes()

    # Two usable languages agreeing on the new parent path is a real
    # move, still adopted after the batch.
    assert season.url == OTHER_URL_UNUSABLE_PAGES
    assert set(episodes[0].languages) == {"vf", "vostfr"}


@pytest.mark.asyncio
async def test_legitimate_origin_change_from_usable_page_is_preserved():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SEASON_URL_UNUSABLE_PAGES + "vostfr/":
            return redirect_unusable_pages(NEW_SEASON_URL_UNUSABLE_PAGES + "vostfr/")
        if url == NEW_SEASON_URL_UNUSABLE_PAGES + "vostfr/":
            return httpx.Response(200, text=make_html_unusable_pages("lien:101"))
        if url == SEASON_URL_UNUSABLE_PAGES + "vf/":
            return httpx.Response(200, text=make_html_unusable_pages("lien:301"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL_UNUSABLE_PAGES, client=client)
        await season.episodes()

    assert season.url == NEW_SEASON_URL_UNUSABLE_PAGES
    assert season.site_url == "https://new.example.test/"


# --- Catalogue/Season must not refetch everything. ---
CATALOGUE_URL_CACHE = "https://example.test/catalogue/test/"
SEASON_URL_CACHE = "https://example.test/catalogue/test/saison1/"
LANG_COUNT = 9


def make_html_cache():
    declarations = [
        f"var eps1 = {json.dumps(['lien:101', 'lien:102'])};",
        'var epsJeton = "fixture-token";',
        "var epsOrdreFinal = true;",
    ]
    return (
        '<script data-source="bdd">'
        + "".join(declarations)
        + "</script>"
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


@pytest.mark.asyncio
async def test_catalogue_page_concurrent_calls_fetch_once():
    requests = []

    async def handler(request):
        requests.append(request)
        await asyncio.sleep(0.05)
        return httpx.Response(200, text="<html>page</html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue(CATALOGUE_URL_CACHE, client=client)
        pages = await asyncio.gather(*(catalogue.page() for _ in range(5)))
        assert pages == ["<html>page</html>"] * 5
        assert await catalogue.page() == "<html>page</html>"
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_season_episodes_concurrent_and_sequential_fetch_once():
    requests = []

    async def handler(request):
        requests.append(request.url.path)
        await asyncio.sleep(0.02)
        if request.url.path.endswith("/vostfr/"):
            return httpx.Response(200, text=make_html_cache())
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL_CACHE, client=client)
        results = await asyncio.gather(*(season.episodes() for _ in range(3)))
        assert [[e.name for e in eps] for eps in results] == [
            ["Episode 1", "Episode 2"]
        ] * 3
        assert len(requests) == LANG_COUNT
        episodes = await season.episodes()
        assert [e.name for e in episodes] == ["Episode 1", "Episode 2"]
        assert len(requests) == LANG_COUNT
        await season.episodes(refresh=True)
        assert len(requests) == 2 * LANG_COUNT


@pytest.mark.asyncio
async def test_season_get_all_pages_cached_until_refresh():
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.url.path.endswith("/vostfr/"):
            return httpx.Response(200, text=make_html_cache())
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL_CACHE, client=client)
        pages = await season.get_all_pages()
        assert [page.lang_id for page in pages] == ["vostfr"]
        pages.clear()
        again = await season.get_all_pages()
        assert [page.lang_id for page in again] == ["vostfr"]
        assert len(requests) == LANG_COUNT
        await season.get_all_pages(refresh=True)
        assert len(requests) == 2 * LANG_COUNT


@pytest.mark.asyncio
async def test_season_failure_is_not_cached_and_refresh_failure_invalidates():
    available = False
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if available and request.url.path.endswith("/vostfr/"):
            return httpx.Response(200, text=make_html_cache())
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL_CACHE, client=client)
        with pytest.raises(EpisodeDataUnavailableError):
            await season.episodes()
        available = True
        assert len(await season.episodes()) == 2
        assert len(requests) == 2 * LANG_COUNT
        available = False
        with pytest.raises(EpisodeDataUnavailableError):
            await season.episodes(refresh=True)
        with pytest.raises(EpisodeDataUnavailableError):
            await season.episodes()
        assert len(requests) == 4 * LANG_COUNT


# --- Catalogue client/cache lifecycle. ---
SITE_URL = "https://example.test/"
CATALOGUE_URL_REFRESH = "https://example.test/catalogue/alpha/"


def _page_html(season: str) -> str:
    return (
        "<html><body><script>"
        f'panneauAnime("{season}", "saison1/vostfr");'
        "</script></body></html>"
    )


class _ScriptedSite:
    """MockTransport handler replaying (status, text) steps, counting GETs."""

    def __init__(self, steps: list[tuple[int, str]]) -> None:
        self.steps = steps
        self.gets = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.gets += 1
        status, text = self.steps[min(self.gets - 1, len(self.steps) - 1)]
        return httpx.Response(status, text=text)


@pytest.mark.asyncio
async def test_page_refresh_refetches_after_definitive_404() -> None:
    site = _ScriptedSite([(404, "gone"), (200, _page_html("Saison 1"))])
    async with httpx.AsyncClient(transport=httpx.MockTransport(site)) as client:
        catalogue = Catalogue(CATALOGUE_URL_REFRESH, client=client)

        with pytest.raises(SiteRequestError) as first:
            await catalogue.page()
        assert first.value.status_code == 404
        # Remembered without a new GET while refresh is not asked.
        with pytest.raises(SiteRequestError):
            await catalogue.page()
        assert site.gets == 1

        assert await catalogue.page(refresh=True) == _page_html("Saison 1")
        assert site.gets == 2
        # The refreshed page replaces the remembered error in cache.
        assert await catalogue.page() == _page_html("Saison 1")
        assert site.gets == 2


@pytest.mark.asyncio
async def test_cached_page_without_refresh_issues_no_get() -> None:
    site = _ScriptedSite([(200, "v1"), (200, "v2")])
    async with httpx.AsyncClient(transport=httpx.MockTransport(site)) as client:
        catalogue = Catalogue(CATALOGUE_URL_REFRESH, client=client)

        assert await catalogue.page() == "v1"
        assert await catalogue.page() == "v1"
        assert site.gets == 1

        assert await catalogue.page(refresh=True) == "v2"
        assert site.gets == 2
        assert await catalogue.page() == "v2"
        assert site.gets == 2


@pytest.mark.asyncio
async def test_failed_refresh_replaces_stale_cache() -> None:
    site = _ScriptedSite(
        [(200, _page_html("Saison 1")), (404, "gone"), (200, _page_html("Saison 2"))]
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(site)) as client:
        catalogue = Catalogue(CATALOGUE_URL_REFRESH, client=client)

        assert await catalogue.page() == _page_html("Saison 1")
        with pytest.raises(SiteRequestError):
            await catalogue.page(refresh=True)
        # The stale page is gone: the definitive error is what is
        # remembered now, still without a new GET.
        with pytest.raises(SiteRequestError):
            await catalogue.page()
        assert site.gets == 2

        assert await catalogue.page(refresh=True) == _page_html("Saison 2")
        assert site.gets == 3


@pytest.mark.asyncio
async def test_seasons_refresh_parity() -> None:
    site = _ScriptedSite([(200, _page_html("Saison 1")), (200, _page_html("Saison 2"))])
    async with httpx.AsyncClient(transport=httpx.MockTransport(site)) as client:
        catalogue = Catalogue(CATALOGUE_URL_REFRESH, client=client)

        assert [season.name for season in await catalogue.seasons()] == ["Saison 1"]
        assert [season.name for season in await catalogue.seasons()] == ["Saison 1"]
        assert site.gets == 1

        refreshed = await catalogue.seasons(refresh=True)
        assert [season.name for season in refreshed] == ["Saison 2"]
        assert site.gets == 2


@pytest.mark.asyncio
async def test_closed_parent_raises_typed_error_not_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = (
        '<div class="as-carte" data-url="/catalogue/alpha/" '
        'data-nom="Alpha" data-img="https://example.test/alpha.jpg">'
        "<h3>Alpha</h3></div>"
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/catalogue/alpha/":
            return httpx.Response(200, text=_page_html("Saison 1"))
        return httpx.Response(200, text=f"<html><body>{card}</body></html>")

    def fake_internal_client(**_kwargs: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(site_http, "make_internal_client", fake_internal_client)

    parent = AnimeSama(SITE_URL)
    (catalogue,) = await parent.search("alpha")
    await parent.aclose()

    with pytest.raises(SiteRequestError, match="closed"):
        await catalogue.page()
    with pytest.raises(SiteRequestError, match="closed"):
        await catalogue.seasons(refresh=True)


# --- Closed shared client, converted in the seam. ---
SITE_URL_CLOSED_CLIENT = "https://example.test/"
CATALOGUE_PAGE = (
    "<html><body><script>"
    'panneauAnime("Saison 1", "saison1/vostfr");'
    "</script></body></html>"
)
SEASON_PAGE = (
    '<script data-source="bdd">var eps1 = ["lien:101"];'
    'var epsJeton = "fixture-token"; var epsOrdreFinal = true;</script>'
    "<script>resetListe();\n\tfinirListe(1);\n}</script>"
)
CARD = (
    '<div class="as-carte" data-url="/catalogue/alpha/" '
    'data-nom="Alpha" data-img="https://example.test/alpha.jpg">'
    "<h3>Alpha</h3></div>"
)


def _parent(monkeypatch: pytest.MonkeyPatch) -> AnimeSama:
    """An owning AnimeSama whose internal client hits a mock site."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/catalogue/":
            return httpx.Response(200, text=f"<html><body>{CARD}</body></html>")
        if path == "/catalogue/alpha/":
            return httpx.Response(200, text=CATALOGUE_PAGE)
        if path == "/catalogue/alpha/saison1/vostfr/":
            return httpx.Response(200, text=SEASON_PAGE)
        if path == "/api/lien.php":
            return httpx.Response(200, json={"u": "https://video.test/1"})
        return httpx.Response(404)

    def fake_internal_client(**_kwargs: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(site_http, "make_internal_client", fake_internal_client)
    _delays, fake_sleep = make_sleep_recorder()
    return AnimeSama(SITE_URL_CLOSED_CLIENT, sleep=fake_sleep)


@pytest.mark.asyncio
async def test_closed_parent_season_episodes_raise_site_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = _parent(monkeypatch)
    (catalogue,) = await parent.search("alpha")
    (season,) = await catalogue.seasons()
    await parent.aclose()

    # The cached catalogue page is still served without a GET.
    assert await catalogue.page() == CATALOGUE_PAGE
    with pytest.raises(SiteRequestError, match="closed"):
        await season.episodes()


@pytest.mark.asyncio
async def test_closed_parent_search_and_homepage_raise_site_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = _parent(monkeypatch)
    await parent.aclose()

    with pytest.raises(SiteRequestError, match="closed"):
        await parent.search("alpha")
    with pytest.raises(SiteRequestError, match="closed"):
        await parent.new_episodes()


@pytest.mark.asyncio
async def test_closed_parent_link_resolution_raises_site_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = _parent(monkeypatch)
    (catalogue,) = await parent.search("alpha")
    (season,) = await catalogue.seasons()
    (episode,) = await season.episodes()
    resolver = episode.languages["vostfr"].resolver
    assert resolver is not None
    await parent.aclose()

    with pytest.raises(SiteRequestError, match="closed"):
        await resolver.resolve("lien:101")


@pytest.mark.asyncio
async def test_get_with_retries_closed_client_issues_no_get() -> None:
    gets = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal gets
        gets += 1
        return httpx.Response(200, text="ok")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await client.aclose()
    with pytest.raises(SiteRequestError, match="closed"):
        await get_with_retries(client, "https://example.test/page")
    assert gets == 0


@pytest.mark.asyncio
async def test_get_with_retries_converts_closed_runtime_error() -> None:
    # The client reports open but httpx raises its closed-client
    # RuntimeError anyway (closed between the pre-check and the send).
    def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("Cannot send a request, as the client has been closed.")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError, match="closed") as excinfo:
            await get_with_retries(client, "https://example.test/page")
    assert isinstance(excinfo.value.__cause__, RuntimeError)


@pytest.mark.asyncio
async def test_get_with_retries_client_closed_during_retry() -> None:
    gets = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal gets
        gets += 1
        return httpx.Response(500, text="server error")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def closing_sleep(_delay: float) -> None:
        await client.aclose()

    with pytest.raises(SiteRequestError, match="closed"):
        await get_with_retries(client, "https://example.test/page", sleep=closing_sleep)
    assert gets == 1


@pytest.mark.asyncio
async def test_get_with_retries_does_not_mask_other_runtime_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("unrelated boom")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RuntimeError, match="unrelated boom") as excinfo:
            await get_with_retries(client, "https://example.test/page")
    assert excinfo.value.__class__ is RuntimeError


# --- LinkResolver single-flight + atomic load. ---
PAGE_URL = "https://example.test/saison1/vostfr/"
HTML = (
    '<script data-source="bdd">var eps1 = ["lien:11", "lien:12"];'
    ' var epsJeton = "fresh-token"; var epsOrdreFinal = true;</script>'
)


async def _no_sleep(_delay: float) -> None:
    return None


def _resolver(client: httpx.AsyncClient) -> LinkResolver:
    resolver = LinkResolver(client, PAGE_URL, sleep=_no_sleep)
    resolver.data = parse_page(HTML)
    return resolver


@pytest.mark.asyncio
async def test_ten_concurrent_resolves_of_same_lien_make_one_api_call():
    api_requests = []

    class SlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            api_requests.append(request)
            await asyncio.sleep(0.05)
            return httpx.Response(
                200, json={"u": "https://video.test/2"}, request=request
            )

    async with httpx.AsyncClient(transport=SlowTransport()) as client:
        resolver = _resolver(client)
        results = await asyncio.wait_for(
            asyncio.gather(*(resolver.resolve("lien:12") for _ in range(10))),
            timeout=5,
        )

    assert results == ["https://video.test/2"] * 10
    assert len(api_requests) == 1
    assert resolver.cache == {("fresh-token", "12"): "https://video.test/2"}


@pytest.mark.asyncio
async def test_concurrent_resolves_of_different_liens_stay_parallel():
    arrived = []
    both_arrived = asyncio.Event()

    class BarrierTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            arrived.append(request.url.params["l"])
            if len(arrived) == 2:
                both_arrived.set()
            await asyncio.wait_for(both_arrived.wait(), timeout=2)
            return httpx.Response(
                200,
                json={"u": f"https://video.test/{request.url.params['l']}"},
                request=request,
            )

    async with httpx.AsyncClient(transport=BarrierTransport()) as client:
        resolver = _resolver(client)
        results = await asyncio.wait_for(
            asyncio.gather(resolver.resolve("lien:11"), resolver.resolve("lien:12")),
            timeout=5,
        )

    assert results == ["https://video.test/11", "https://video.test/12"]
    assert sorted(arrived) == ["11", "12"]


@pytest.mark.asyncio
async def test_concurrent_resolves_share_one_terminal_failure():
    api_requests = []

    class SlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            api_requests.append(request)
            await asyncio.sleep(0.05)
            if len(api_requests) == 1:
                return httpx.Response(200, json={"erreur": "absent"}, request=request)
            return httpx.Response(
                200, json={"u": "https://video.test/2"}, request=request
            )

    async with httpx.AsyncClient(transport=SlowTransport()) as client:
        resolver = _resolver(client)
        results = await asyncio.wait_for(
            asyncio.gather(
                *(resolver.resolve("lien:12") for _ in range(5)),
                return_exceptions=True,
            ),
            timeout=5,
        )
        assert len(api_requests) == 1
        assert all(isinstance(result, LinkError) for result in results)
        assert resolver.cache == {}
        # The shared failure is not sticky: a later resolve retries.
        assert await resolver.resolve("lien:12") == "https://video.test/2"
        assert len(api_requests) == 2


@pytest.mark.asyncio
async def test_failed_load_parse_leaves_page_url_data_and_cache_unchanged():
    def handler(request):
        if request.url.path == "/saison1/vostfr/":
            return httpx.Response(
                302, headers={"Location": "https://example.test/saison1/final/"}
            )
        return httpx.Response(200, text="<html>verification</html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = _resolver(client)
        old_data = resolver.data
        resolver.cache = {("fresh-token", "12"): "https://video.test/2"}
        with pytest.raises(LinkError):
            await resolver.load()

    assert resolver.page_url == PAGE_URL
    assert resolver.data is old_data
    assert resolver.cache == {("fresh-token", "12"): "https://video.test/2"}


@pytest.mark.asyncio
async def test_successful_load_commits_page_url_data_and_cache_clear():
    def handler(request):
        if request.url.path == "/saison1/vostfr/":
            return httpx.Response(
                302, headers={"Location": "https://example.test/saison1/final/"}
            )
        return httpx.Response(200, text=HTML.replace("fresh-token", "renewed"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = _resolver(client)
        resolver.cache = {("fresh-token", "12"): "https://video.test/2"}
        await resolver.load()

    assert resolver.page_url == "https://example.test/saison1/final/"
    assert resolver.data is not None
    assert resolver.data.token == "renewed"
    assert resolver.cache == {}


@pytest.mark.asyncio
async def test_cancelling_one_waiter_keeps_shared_resolution_alive():
    api_requests = []
    started = asyncio.Event()

    class SlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            api_requests.append(request)
            started.set()
            await asyncio.sleep(0.05)
            return httpx.Response(
                200, json={"u": "https://video.test/2"}, request=request
            )

    async with httpx.AsyncClient(transport=SlowTransport()) as client:
        resolver = _resolver(client)
        first = asyncio.create_task(resolver.resolve("lien:12"))
        second = asyncio.create_task(resolver.resolve("lien:12"))
        await asyncio.wait_for(started.wait(), timeout=5)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert await asyncio.wait_for(second, timeout=5) == "https://video.test/2"

    assert len(api_requests) == 1
