"""Tour 2, vague 2, point 10: control characters in config values.

A legacy config may carry a DEL (U+007F) -- or any other control
character -- inside a string value, written with a TOML ``\\uXXXX``
escape. Migration renders the kept values back to TOML; if the
rendered file holds a literal control character, TOML forbids it,
the next launch reads the file as unreadable and the settings are
backed up and reset to defaults. The rendered file must round-trip:
every control character escaped, values preserved, no reset.
"""

import tomllib
from pathlib import Path

import pytest

from anime_sama_api.cli import config as config_module

CONTROL_CHARS = "".join(chr(code) for code in [*range(0x20), 0x7F])


def test_rendered_config_round_trips_control_characters() -> None:
    values = config_module._default_user_values()
    values["download_path"] = f"C:/dl{CONTROL_CHARS}end"
    values["internal_player_command"] = [f"mpv{CONTROL_CHARS}"]
    rendered = config_module._render_user_config(values)
    parsed = tomllib.loads(rendered)
    assert parsed["download_path"] == values["download_path"]
    assert parsed["internal_player_command"] == values["internal_player_command"]


def test_migration_with_del_survives_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    system_dir = tmp_path / "system-config"
    system_dir.mkdir()
    system_file = system_dir / "config.toml"
    # Legacy file (no config_version): download_path carries a DEL
    # written as the TOML escape, plus a non-default kept setting.
    system_file.write_bytes(b'download_path = "C:/dl\\u007Fend"\ndownload = false\n')
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )

    first = config_module._load_user_config()
    assert first["download_path"] == "C:/dl\x7fend"
    assert first["download"] is False

    # The migrated file must be readable as-is: a second load keeps
    # the same values instead of backing up and resetting them.
    second = config_module._load_user_config()
    assert second == first
    backups = sorted(system_dir.glob("config.toml.bak-*"))
    assert len(backups) == 1  # only the one-shot migration backup
