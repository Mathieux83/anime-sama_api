"""Offline tests for the CI live-deselection rule.

The rule lives in tests/conftest.py (pytest_collection_modifyitems) on
top of should_deselect_live/partition_live_items in tests/helpers.py:
live tests run by default locally, are deselected under CI (the CI
environment variable is present) so CI stays deterministic and
offline, and an explicit -m expression is always honoured. These
tests drive the hook with stub config/items; no network involved.
"""

from types import SimpleNamespace

import pytest

from tests.conftest import pytest_collection_modifyitems
from tests.helpers import should_deselect_live


class StubItem:
    def __init__(self, *, live: bool) -> None:
        self._live = live

    def get_closest_marker(self, name: str):
        return object() if name == "live" and self._live else None


def make_config(markexpr: str, deselected_sink: list) -> SimpleNamespace:
    def record(items) -> None:
        deselected_sink.extend(items)

    return SimpleNamespace(
        option=SimpleNamespace(markexpr=markexpr),
        hook=SimpleNamespace(pytest_deselected=record),
    )


@pytest.mark.parametrize(
    ("markexpr", "env", "expected"),
    [
        ("", {"CI": "true"}, True),
        ("", {"CI": ""}, True),  # presence is what counts
        ("", {}, False),
        ("live", {"CI": "true"}, False),
        ("not live", {"CI": "true"}, False),
        ("live", {}, False),
    ],
)
def test_should_deselect_live(markexpr, env, expected):
    assert should_deselect_live(markexpr, env) is expected


def test_hook_deselects_live_under_ci_without_markexpr(monkeypatch):
    monkeypatch.setenv("CI", "true")
    live_item = StubItem(live=True)
    offline_item = StubItem(live=False)
    items = [live_item, offline_item]
    deselected: list = []

    pytest_collection_modifyitems(make_config("", deselected), items)

    assert items == [offline_item]
    assert deselected == [live_item]


def test_hook_keeps_live_under_ci_with_explicit_markexpr(monkeypatch):
    monkeypatch.setenv("CI", "true")
    items = [StubItem(live=True), StubItem(live=False)]
    deselected: list = []

    pytest_collection_modifyitems(make_config("live", deselected), items)

    assert len(items) == 2
    assert deselected == []


def test_hook_keeps_live_locally_without_ci(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    items = [StubItem(live=True), StubItem(live=False)]
    deselected: list = []

    pytest_collection_modifyitems(make_config("", deselected), items)

    assert len(items) == 2
    assert deselected == []
