"""Revue 5 point 5: Season identity and canonical-origin adoption.

``Season.__eq__``/``__hash__`` followed the mutable ``url``, which
adoption moves (pure origin change from one language, path change
from two concordant languages): a season already in a set/dict
changed hash mid-flight, exactly the corruption Catalogue fixed in
tour 5 vague 2 point 7. Identity is now the immutable construction
URL, mirroring Catalogue.

Adoption and identity also compared the raw netloc, so equivalent
origin spellings (host case, a trailing DNS root dot, an explicit
default port) counted as an origin change, twins spelled
``EXAMPLE.test.`` / ``example.test`` were not equal, and language
votes for ``new.test.`` / ``new.test`` disagreed and adopted
nothing. Page URLs are now canonicalised once in
``validated_page_url`` (``canonical_host`` + effective port: the
default port is dropped, a non-default port kept), so identity,
votes and adoption all compare the same canonical origin. Invalid
hosts stay rejected and another series/path is still never adopted
outside the existing contracts (Catalogue: pure origin only;
Season: path change only from concordant languages).
"""

import json

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.season import Season
from tests.helpers import make_sleep_recorder, recording_client

CATALOGUE_HTML = '<script>panneauAnime("Saison 1", "saison1/vostfr");</script>'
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
            return httpx.Response(200, text=CATALOGUE_HTML)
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
            return httpx.Response(200, text=CATALOGUE_HTML)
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
