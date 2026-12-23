"""Tour 5 vague 2 point 7: catalogue identity vs redirect adoption.

``Catalogue._fetch_page`` adopted any valid final URL after redirects,
including another series' catalogue path, while ``__eq__``/``__hash__``
followed the mutable ``url``: a catalogue already in a set/dict changed
hash mid-flight (lookup lost, duplicates admitted) and silently became
a different series (name/metadata of the old one, seasons of the new
one). Adoption now follows the season prudence (tour 4 vague 1
point 5) with a single vote: only a pure origin change (scheme/host
moved, catalogue path identical) -- the legitimate domain migration --
is adopted; a different catalogue path is never adopted from one
redirect. Identity is immutable: ``__eq__``/``__hash__`` use the URL
the catalogue was constructed with, so even a legitimate origin
migration keeps set/dict membership coherent.
"""

import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from tests.helpers import make_sleep_recorder, recording_client

pytest_plugins = ("pytest_asyncio",)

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
