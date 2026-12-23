"""Tour 4 vague 2 point 9: episode merge must stay linear (audit).

``Season._extend_episodes`` rescanned and re-sliced the remaining
current episodes for every new name, so merging 8 000 names took
~2.25 s despite the 10 000-name cap (quadratic scan + slice). The
merge now indexes the remaining positions per name; order and
duplicate consumption must stay exactly as before: a new name
matches the first still-unemitted current episode with that name,
skipped current episodes are emitted before the match, unmatched
new names are inserted in place, and a name already passed is
never matched again.
"""

import time

from anime_sama_api.episode import Languages, Players
from anime_sama_api.langs import LangId
from anime_sama_api.season import Season, SeasonLangPage

LIMIT_S = 1.0


def _current(*names: str) -> list[tuple[str, Languages]]:
    return [
        (
            name,
            Languages({"vostfr": Players([f"https://example.test/old/{index}"])}),
        )
        for index, name in enumerate(names)
    ]


def _extend(
    current: list[tuple[str, Languages]], *names: str
) -> list[tuple[str, Languages]]:
    players = [
        Players([f"https://example.test/new/{index}"]) for index in range(len(names))
    ]
    return Season._extend_episodes(
        current, (SeasonLangPage("vf"), list(names), players)
    )


def _snapshot(
    episodes: list[tuple[str, Languages]],
) -> list[tuple[str, dict[LangId, list[str]]]]:
    return [
        (name, {lang: list(players) for lang, players in languages.items()})
        for name, languages in episodes
    ]


def test_merge_preserves_order_and_never_rematches_passed_names() -> None:
    merged = _extend(_current("A", "B", "C", "D"), "X", "C", "Y", "A")

    assert _snapshot(merged) == [
        ("X", {"vf": ["https://example.test/new/0"]}),
        ("A", {"vostfr": ["https://example.test/old/0"]}),
        ("B", {"vostfr": ["https://example.test/old/1"]}),
        (
            "C",
            {
                "vostfr": ["https://example.test/old/2"],
                "vf": ["https://example.test/new/1"],
            },
        ),
        ("Y", {"vf": ["https://example.test/new/2"]}),
        ("A", {"vf": ["https://example.test/new/3"]}),
        ("D", {"vostfr": ["https://example.test/old/3"]}),
    ]


def test_merge_consumes_duplicate_current_names_in_order() -> None:
    merged = _extend(_current("A", "B", "A", "A"), "A", "A", "B", "A")

    assert _snapshot(merged) == [
        (
            "A",
            {
                "vostfr": ["https://example.test/old/0"],
                "vf": ["https://example.test/new/0"],
            },
        ),
        ("B", {"vostfr": ["https://example.test/old/1"]}),
        (
            "A",
            {
                "vostfr": ["https://example.test/old/2"],
                "vf": ["https://example.test/new/1"],
            },
        ),
        ("B", {"vf": ["https://example.test/new/2"]}),
        (
            "A",
            {
                "vostfr": ["https://example.test/old/3"],
                "vf": ["https://example.test/new/3"],
            },
        ),
    ]


def test_merge_appends_duplicate_new_names_beyond_current_ones() -> None:
    merged = _extend(_current("A"), "A", "A")

    assert _snapshot(merged) == [
        (
            "A",
            {
                "vostfr": ["https://example.test/old/0"],
                "vf": ["https://example.test/new/0"],
            },
        ),
        ("A", {"vf": ["https://example.test/new/1"]}),
    ]


def test_merge_with_empty_side_keeps_the_other_order() -> None:
    assert [name for name, _ in _extend([], "B", "A", "B")] == ["B", "A", "B"]
    assert _snapshot(_extend(_current("A", "B"))) == [
        ("A", {"vostfr": ["https://example.test/old/0"]}),
        ("B", {"vostfr": ["https://example.test/old/1"]}),
    ]


def test_merge_8000_unmatched_names_is_fast() -> None:
    current = [
        (f"old-{index}", Languages({"vostfr": Players()})) for index in range(8000)
    ]
    names = [f"new-{index}" for index in range(8000)]
    players = [Players()] * 8000

    start = time.perf_counter()
    merged = Season._extend_episodes(current, (SeasonLangPage("vf"), names, players))
    elapsed = time.perf_counter() - start

    assert [name for name, _ in merged] == names + [
        f"old-{index}" for index in range(8000)
    ]
    assert elapsed < LIMIT_S, f"merge took {elapsed:.3f}s"
