"""Tour 3 vague 2 point 10: local writes must not follow symlinks.

``_write_user_config`` wrote a fixed ``config.toml.tmp`` name, so a
symlink planted there redirected the config write onto its target;
``_write_site_url_cache`` wrote ``last_site_url.json`` directly, so a
symlink planted there did the same. Both writes must go through a
uniquely named temporary file created exclusively (``xb`` /
O_EXCL, refusing a planted symlink like the existing config backup)
and land with ``os.replace``, which replaces a destination symlink
itself instead of following it.

A ``prefer_languages`` value nested thousands of levels deep made
``tomllib`` raise ``RecursionError`` straight through
``load_config``. That is an unreadable config file, so it follows
the existing contract: backup, clean default, warning.
"""

import json
import logging
import tomllib
from pathlib import Path
from typing import Any

import pytest

from anime_sama_api import top_level
from anime_sama_api.cli import config as config_module


def _plant_symlink(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlink creation is not permitted here")


def test_config_write_does_not_follow_planted_tmp_symlink(
    tmp_path: Path,
) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"victim")
    config_file = tmp_path / "config.toml"
    planted = tmp_path / "config.toml.tmp"
    _plant_symlink(planted, victim)

    config_module._write_user_config(config_file, config_module._default_user_values())

    assert victim.read_bytes() == b"victim"
    assert planted.is_symlink()
    data = tomllib.loads(config_file.read_text(encoding="utf-8"))
    assert data["config_version"] == config_module.CONFIG_VERSION
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "config.toml",
        "config.toml.tmp",
        "victim.txt",
    ]


def test_site_url_cache_write_does_not_follow_symlink(
    tmp_path: Path,
) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"victim")
    cache = tmp_path / "last_site_url.json"
    _plant_symlink(cache, victim)

    top_level._write_site_url_cache(cache, "https://anime-sama.pw")

    assert victim.read_bytes() == b"victim"
    assert not cache.is_symlink()
    payload = json.loads(cache.read_text(encoding="utf-8"))
    assert payload["url"] == "https://anime-sama.pw"
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "last_site_url.json",
        "victim.txt",
    ]


def test_local_writes_use_exclusive_unique_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # O_EXCL proof that does not depend on symlink permission: every
    # write must open a uniquely named tmp with "xb" (O_CREAT|O_EXCL),
    # never the fixed tmp name nor the destination itself, and a
    # pre-existing fixed-name tmp file must be left untouched.
    fixed_tmp = tmp_path / "config.toml.tmp"
    fixed_tmp.write_bytes(b"keep")
    opened: list[tuple[str, str]] = []
    real_open = Path.open

    def recording_open(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        opened.append((self.name, mode))
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", recording_open)
    config_file = tmp_path / "config.toml"
    config_module._write_user_config(config_file, config_module._default_user_values())
    cache = tmp_path / "last_site_url.json"
    top_level._write_site_url_cache(cache, "https://anime-sama.pw")

    assert len(opened) == 2
    assert all(mode == "xb" for _, mode in opened)
    names = [name for name, _ in opened]
    assert len(set(names)) == 2
    assert not set(names) & {
        "config.toml",
        "config.toml.tmp",
        "last_site_url.json",
    }
    assert fixed_tmp.read_bytes() == b"keep"
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "config.toml",
        "config.toml.tmp",
        "last_site_url.json",
    ]


def test_deeply_nested_toml_is_backed_up_and_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    system_dir = tmp_path / "system-config"
    system_dir.mkdir()
    system_file = system_dir / "config.toml"
    depth = 5000
    original = (
        "prefer_languages = " + "[" * depth + '"VOSTFR"' + "]" * depth + "\n"
    ).encode("utf-8")
    system_file.write_bytes(original)
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )

    with caplog.at_level(logging.WARNING, logger=config_module.logger.name):
        config = config_module.load_config()

    assert config.download is True
    backups = [p for p in system_dir.iterdir() if ".bak-" in p.name]
    assert len(backups) == 1
    assert backups[0].read_bytes() == original
    data = tomllib.loads(system_file.read_text(encoding="utf-8"))
    assert data["prefer_languages"] == ["VOSTFR"]
    assert "unreadable" in caplog.text
