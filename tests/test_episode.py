"""Players behaviour, including the swapPlayers compatibility alias."""

from anime_sama_api.episode import Players


def test_swap_players_swaps_first_two_entries():
    players = Players(["https://a.test/1", "https://b.test/2"])
    # Players.__init__ already swapped once.
    assert list(players) == ["https://b.test/2", "https://a.test/1"]
    players.swap_players()
    assert list(players) == ["https://a.test/1", "https://b.test/2"]


def test_swap_players_old_name_still_works():
    players = Players(["https://a.test/1", "https://b.test/2"])
    players.swapPlayers()
    assert list(players) == ["https://a.test/1", "https://b.test/2"]
    assert Players.swapPlayers is Players.swap_players


def test_swap_players_is_noop_below_two_entries():
    players = Players(["https://a.test/1"])
    players.swapPlayers()
    assert list(players) == ["https://a.test/1"]


def test_plain_players_resolver_is_none():
    assert Players(["https://example.com/a"]).resolver is None


def test_rename_aliases_keep_working():
    from anime_sama_api.cli.error_handling import YDL_log_filter, ydl_log_filter
    from anime_sama_api.utils import is_Literal, is_literal

    assert is_Literal is is_literal
    assert YDL_log_filter is ydl_log_filter
