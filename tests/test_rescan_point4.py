"""Rescan point 4: an unknown language ID must not crash episode access.

``Languages`` accepted any key, then ``availables`` and
``candidates_for`` raised ``KeyError`` on ``id2lang[lang_id]`` for an
ID outside the known ``LangId`` set (a new site language, a caller
typo). Unknown IDs are dropped at construction, with a warning naming
the ID; known IDs keep working through both access paths.
"""

import logging
from typing import cast

from anime_sama_api.episode import Episode, Languages, Players, candidates_for
from anime_sama_api.langs import LangId

# Not a real LangId: cast, because the runtime value is the point.
UNKNOWN = cast(LangId, "vxx")


def test_unknown_lang_id_dropped_at_construction_with_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.episode"):
        languages = Languages(
            {
                "vostfr": Players(["https://a.test/1"]),
                UNKNOWN: Players(["https://b.test/2"]),
            }
        )

    assert list(languages) == ["vostfr"]
    assert "vxx" in caplog.text
    # Both former KeyError sites work on the filtered mapping.
    assert list(languages.availables) == ["VOSTFR"]
    episode = Episode(languages)
    refs = [ref for _lang, _players, ref in candidates_for(episode, ["VOSTFR"])]
    assert refs == ["https://a.test/1"]


def test_unknown_lang_id_kwarg_dropped_with_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.episode"):
        languages = Languages(
            vostfr=Players(["https://a.test/1"]),
            vxx=Players(["https://b.test/2"]),
        )

    assert list(languages) == ["vostfr"]
    assert "vxx" in caplog.text


def test_only_unknown_lang_id_leaves_empty_languages(caplog):
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.episode"):
        languages = Languages({UNKNOWN: Players(["https://b.test/2"])})

    assert languages == {}
    assert "vxx" in caplog.text
    assert languages.availables == {}
