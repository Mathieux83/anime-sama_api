"""Shared fixtures and collection rules for the test suite.

Live tests resolve the current Anime-Sama site once per session through
find_site_url() (the provider chain) instead of hard-coding a domain:
the site moves from time to time (e.g. the .to -> .tv transfer), and a
baked-in host rots silently at the next migration. The expected
catalogue/season objects are then built from the resolved base URL, and
rebuilt per test so no HTTP client is shared across event loops.

Collection rule: live tests are part of the default local run. Under CI
(the CI environment variable is present) they are deselected so CI
stays deterministic and offline, unless an explicit -m expression was
given; see should_deselect_live in tests/helpers.py.
"""

import os

import pytest

from anime_sama_api.top_level import AnimeSama, find_site_url
from tests.data import catalogue_data, season_data
from tests.data.catalogue_data import LiveCatalogues
from tests.data.season_data import LiveSeasons
from tests.helpers import partition_live_items, run_sync, should_deselect_live


def pytest_collection_modifyitems(config, items):
    if not should_deselect_live(config.option.markexpr, os.environ):
        return
    selected, deselected = partition_live_items(items)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected


@pytest.fixture(scope="session")
def live_site_url() -> str:
    url = run_sync(find_site_url())
    if url is None:
        pytest.fail(
            "find_site_url() could not resolve the current Anime-Sama "
            "site through the provider chain; live tests cannot run."
        )
    return url


@pytest.fixture
def anime_sama(live_site_url: str) -> AnimeSama:
    return AnimeSama(site_url=live_site_url)


@pytest.fixture
def live_catalogues(live_site_url: str) -> LiveCatalogues:
    return catalogue_data.build(live_site_url)


@pytest.fixture
def live_seasons(live_site_url: str) -> LiveSeasons:
    return season_data.build(live_site_url)
