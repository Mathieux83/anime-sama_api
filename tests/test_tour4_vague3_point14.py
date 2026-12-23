"""Tour 4 vague 3 point 14: unbounded local config/cache reads (audit).

A 20 MiB ``config.toml`` or ``last_site_url.json`` used to be read
whole (38-57 MiB peak). Both reads now stop at ~1 MiB: past that the
file is unreadable under the existing contracts -- config is backed
up (in full, streamed), replaced by a clean default and warned
about; the site-URL cache is simply ignored. Normal and exactly
1 MiB files keep working untouched.
"""

import json
import logging
import tomllib
from pathlib import Path

import pytest

from anime_sama_api.cli import config as config_module
from anime_sama_api.top_level import _read_cached_site_url

LIMIT = 1024 * 1024


def _write_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: bytes) -> Path:
    system_dir = tmp_path / "system-config"
    system_dir.mkdir()
    system_file = system_dir / "config.toml"
    system_file.write_bytes(data)
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )
    return system_file


def _config_bytes(total: int) -> bytes:
    head = b"config_version = 1\ndownload = false\n# "
    return head + b"x" * (total - len(head) - 1) + b"\n"


def test_oversize_config_is_backed_up_and_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    original = _config_bytes(LIMIT + 1)
    system_file = _write_config(tmp_path, monkeypatch, original)

    with caplog.at_level(logging.WARNING, logger=config_module.logger.name):
        values = config_module._load_user_config()

    assert values["download"] is True
    backups = [p for p in system_file.parent.iterdir() if ".bak" in p.name]
    assert len(backups) == 1
    assert backups[0].read_bytes() == original
    data = tomllib.loads(system_file.read_text(encoding="utf-8"))
    assert data["config_version"] == config_module.CONFIG_VERSION
    assert data["download"] is True
    assert "unreadable" in caplog.text


@pytest.mark.parametrize("total", [None, LIMIT])
def test_normal_and_exact_limit_config_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, total: int | None
) -> None:
    original = (
        b"config_version = 1\ndownload = false\n"
        if total is None
        else _config_bytes(total)
    )
    system_file = _write_config(tmp_path, monkeypatch, original)

    values = config_module._load_user_config()

    assert values["download"] is False
    assert system_file.read_bytes() == original
    assert [p.name for p in system_file.parent.iterdir()] == ["config.toml"]


def _cache_bytes(total: int) -> bytes:
    payload = json.dumps({"url": "https://anime-sama.pw/"}).encode()
    return payload + b" " * (total - len(payload))


def test_oversize_cache_is_ignored(tmp_path: Path) -> None:
    cache = tmp_path / "last_site_url.json"
    cache.write_bytes(_cache_bytes(LIMIT + 1))
    assert _read_cached_site_url(cache) is None


@pytest.mark.parametrize("total", [None, LIMIT])
def test_normal_and_exact_limit_cache_are_read(
    tmp_path: Path, total: int | None
) -> None:
    cache = tmp_path / "last_site_url.json"
    cache.write_bytes(
        json.dumps({"url": "https://anime-sama.pw/"}).encode()
        if total is None
        else _cache_bytes(total)
    )
    assert _read_cached_site_url(cache) == "https://anime-sama.pw/"
