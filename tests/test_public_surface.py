"""Public surface: no stub methods that only raise NotImplementedError."""

import pytest

from anime_sama_api.catalogue import Catalogue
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
