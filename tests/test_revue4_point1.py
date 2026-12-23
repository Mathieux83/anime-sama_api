"""Revue 4 point 1: deep-JSON cache and card cap counting seen cards.

S1: a deeply nested JSON cache (~800 KiB, under the 1 MiB read cap)
made ``json.loads`` raise ``RecursionError``, which escaped
``_read_cached_site_url`` (only ``OSError``/``ValueError`` were caught)
instead of the cache simply being ignored.

S3: the 500-card cap counted kept cards, not seen cards, so 600
invalid cards (no usable name/link) were all parsed and each logged
its own warning. The cap now counts seen cards, the invalid-card
warning fires once per page, and the truncation contract is
unchanged: first entries kept, excess not parsed, one warning.
"""

import logging
from pathlib import Path

import pytest

from anime_sama_api.top_level import _CatalogueCardParser, _read_cached_site_url

MAX_CARDS = 500


def test_deeply_nested_json_cache_is_ignored(tmp_path: Path) -> None:
    cache = tmp_path / "last_site_url.json"
    depth = 400_000
    cache.write_bytes(b"[" * depth + b"]" * depth)
    assert cache.stat().st_size < 1024 * 1024

    assert _read_cached_site_url(cache) is None


def _valid_cards(count: int) -> str:
    return "".join(
        f'<div class="as-carte" data-url="/catalogue/card{i}/" '
        f'data-nom="Card {i}"></div>'
        for i in range(count)
    )


def _invalid_cards(count: int) -> str:
    return '<div class="as-carte"></div>' * count


def _parse(html: str, caplog: pytest.LogCaptureFixture) -> _CatalogueCardParser:
    parser = _CatalogueCardParser()
    with caplog.at_level(logging.WARNING):
        parser.feed(html)
    return parser


def _warnings(caplog: pytest.LogCaptureFixture, needle: str) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if needle in record.getMessage()
    ]


def test_invalid_cards_count_toward_the_cap_and_warn_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    parser = _parse(_invalid_cards(MAX_CARDS + 100), caplog)

    assert parser.cards == []
    assert len(_warnings(caplog, "Skipping catalogue card")) == 1
    truncation = _warnings(caplog, "truncated")
    assert len(truncation) == 1
    assert str(MAX_CARDS) in truncation[0]


def test_invalid_cards_at_the_cap_do_not_truncate(
    caplog: pytest.LogCaptureFixture,
) -> None:
    parser = _parse(_invalid_cards(MAX_CARDS), caplog)

    assert parser.cards == []
    assert len(_warnings(caplog, "Skipping catalogue card")) == 1
    assert _warnings(caplog, "truncated") == []


def test_seen_cards_bound_the_kept_cards(caplog: pytest.LogCaptureFixture) -> None:
    # 250 invalid cards consume half the budget: only the first 250
    # valid cards after them are kept, the rest are truncated.
    parser = _parse(_invalid_cards(250) + _valid_cards(300), caplog)

    assert [card["name"] for card in parser.cards] == [f"Card {i}" for i in range(250)]
    assert len(_warnings(caplog, "Skipping catalogue card")) == 1
    assert len(_warnings(caplog, "truncated")) == 1


def test_valid_card_truncation_contract_is_preserved(
    caplog: pytest.LogCaptureFixture,
) -> None:
    parser = _parse(_valid_cards(MAX_CARDS + 100), caplog)

    assert len(parser.cards) == MAX_CARDS
    assert parser.cards[0]["name"] == "Card 0"
    assert parser.cards[-1]["name"] == f"Card {MAX_CARDS - 1}"
    assert _warnings(caplog, "Skipping catalogue card") == []
    assert len(_warnings(caplog, "truncated")) == 1
