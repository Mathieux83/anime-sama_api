"""Tour 3 vague 2 point 8: unbounded episode/player counts (finding 8).

``parse_page`` accepted ``epsN`` arrays of any size inside the 10 MiB
body cap: millions of empty strings extrapolated to hundreds of MB
of rows, and the season merge over them was quadratic. The page is
now capped at 10 000 episodes and 64 player references per episode,
refused with a clear ``LinkError`` before the costly list is built
where possible. Exactly at each cap stays accepted.
"""

import pytest

from anime_sama_api.link_resolver import LinkError, parse_page

_URL = '"https://e.test/v"'


def _html(script: str) -> str:
    return f'<script data-source="bdd">{script}</script>'


def _episodes(count: int) -> str:
    return "".join(f"var eps{i}=[{_URL}];" for i in range(1, count + 1))


def _refs(count: int, quote: str = '"') -> str:
    return ",".join([f"{quote}https://e.test/v{quote}"] * count)


def test_exactly_10000_episodes_accepted():
    data = parse_page(_html(_episodes(10_000)))
    assert len(data.players) == 10_000
    assert data.players[1] == ["https://e.test/v"]
    assert data.players[10_000] == ["https://e.test/v"]


def test_10001_episodes_refused():
    with pytest.raises(LinkError, match=r"Too many episodes.*10000"):
        parse_page(_html(_episodes(10_001)))


def test_duplicate_episode_at_cap_still_overwrites():
    # The cap bounds distinct episodes (the dict that is built and
    # merged), so redeclaring an existing epsN at the cap keeps the
    # previous last-wins behaviour instead of being refused.
    script = _episodes(10_000) + 'var eps1=["https://e.test/other"];'
    data = parse_page(_html(script))
    assert len(data.players) == 10_000
    assert data.players[1] == ["https://e.test/other"]


def test_exactly_64_refs_accepted():
    data = parse_page(_html(f"var eps1=[{_refs(64)}];"))
    assert data.players == {1: ["https://e.test/v"] * 64}


def test_65_refs_refused():
    with pytest.raises(LinkError, match=r"Too many player references.*64"):
        parse_page(_html(f"var eps1=[{_refs(65)}];"))


def test_refs_cap_checked_before_json_construction():
    # Single-quoted refs are invalid JSON for raw_decode: getting the
    # cap error (not the syntax error) proves the count is checked
    # on the masked view before the list is built.
    with pytest.raises(LinkError, match=r"Too many player references.*64"):
        parse_page(_html(f"var eps1=[{_refs(65, quote=chr(39))}];"))


def test_refs_cap_not_bypassed_by_nested_first_element():
    # A nested first element must not hide the commas after it from
    # the pre-check (counting only up to the first ']' would miss
    # them and raw_decode would build the whole list first).
    with pytest.raises(LinkError, match=r"Too many player references.*64"):
        parse_page(_html(f"var eps1=[[],{_refs(65)}];"))
