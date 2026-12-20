"""Public surface: no stub methods that only raise NotImplementedError."""

import pytest

import anime_sama_api
from anime_sama_api import EpisodeDataUnavailableError
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.season import (
    EpisodeDataUnavailableError as SeasonEpisodeDataUnavailableError,
)
from anime_sama_api.top_level import AnimeSama, EpisodeRelease


@pytest.mark.parametrize(
    ("owner", "name"),
    [
        (Catalogue, "broadcasting_date"),
        (EpisodeRelease, "get_real_episodes"),
        (AnimeSama, "planning"),
        (AnimeSama, "new_scans"),
        (AnimeSama, "new_content"),
        (AnimeSama, "classics"),
        (AnimeSama, "highlights"),
    ],
)
def test_removed_stub_is_not_public_surface(owner, name):
    assert not hasattr(owner, name)


def test_episode_data_unavailable_error_is_public_export():
    assert EpisodeDataUnavailableError is SeasonEpisodeDataUnavailableError
    assert "EpisodeDataUnavailableError" in anime_sama_api.__all__
    assert issubclass(EpisodeDataUnavailableError, RuntimeError)
