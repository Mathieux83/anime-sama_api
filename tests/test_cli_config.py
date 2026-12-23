"""Config loading, audit point 11 v2: minimal user config + migration.

The user ``config.toml`` only holds ``config_version`` and the six
user keys (``prefer_languages``, ``download_path``, ``episode_path``,
``download``, ``show_players``, ``internal_player_command``). Every
other setting (``max_retry_time``, ``format``, ``format_sort``,
``url``, ``provider_url``, ``concurrent_downloads``,
``players_hostname``) is an in-memory default equal to the old
packaged value and never appears in the user file.

Migration is one-shot: a file whose ``config_version`` is absent or
old is backed up to a dated ``.bak`` file and rewritten clean,
keeping the six user values; a file already at the current version
is never rewritten (déjà migré = content and mtime unchanged); a
corrupt file is backed up, replaced by the clean default and
reported with a warning; with no file at all, the minimal default
file is created on first launch.

The current ``config_version`` value is not hardcoded here: tests
that need an up-to-date file probe it from a first launch, so the
suite does not pin its type or number. The ``.bak`` name is only
required to contain ``.bak`` and a date.
"""

import json
import logging
import os
import re
import tomllib
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Self

import pytest

from anime_sama_api.cli import config as config_module

USER_KEYS = {
    "config_version",
    "prefer_languages",
    "download_path",
    "episode_path",
    "download",
    "show_players",
    "internal_player_command",
}

DEFAULT_PREFERS = [
    "ansembed.net",
    "uqload.vc",
    "jamespatterncamera.com",
    "sendvid.com",
    "sibnet.ru",
]

OLD_MTIME = 1_700_000_000


def write_system_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    toml_text: str,
    dir_name: str = "system-config",
) -> Path:
    """Put ``toml_text`` in the system config dir and load from there.

    Written as bytes so fixtures are byte-identical on every
    platform: text mode would translate ``\n`` to ``\r\n`` on
    Windows and break the byte-exact backup assertions. The working
    directory is an empty folder, so a stray ``./config.toml`` can
    never leak into a test.
    """
    system_dir = tmp_path / dir_name
    system_dir.mkdir(parents=True, exist_ok=True)
    system_file = system_dir / "config.toml"
    system_file.write_bytes(toml_text.encode("utf-8"))
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )
    work_dir = tmp_path / "work"
    work_dir.mkdir(exist_ok=True)
    monkeypatch.chdir(work_dir)
    return system_file


def load_player_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, toml_line: str
) -> list[str]:
    write_system_config(tmp_path, monkeypatch, toml_line + "\n")
    return config_module.load_config().internal_player_command


def assert_single_backup(system_file: Path, original: bytes) -> Path:
    """Exactly one dated ``.bak`` next to the config, byte-identical
    to the file as it was before migration, and no other residue."""
    backups = [p for p in system_file.parent.iterdir() if ".bak" in p.name]
    assert len(backups) == 1
    backup = backups[0]
    dated = r"\d{4}[-_]?\d{2}[-_]?\d{2}|\d{2}[-_]\d{2}[-_]\d{4}"
    assert re.search(dated, backup.name)
    assert backup.read_bytes() == original
    assert sorted(p.name for p in system_file.parent.iterdir()) == sorted(
        [system_file.name, backup.name]
    )
    return backup


def assert_no_backup(system_file: Path) -> None:
    assert [p.name for p in system_file.parent.iterdir()] == [system_file.name]


def read_user_toml(system_file: Path) -> dict:
    return tomllib.loads(system_file.read_text(encoding="utf-8"))


def assert_minimal_user_file(system_file: Path) -> dict:
    """The user file holds exactly the version + six user keys."""
    data = read_user_toml(system_file)
    assert set(data) == USER_KEYS
    return data


def assert_memory_defaults(config: config_module.Config) -> None:
    """Removed keys always take the old packaged defaults."""
    assert config.max_retry_time == 1024
    assert config.format == "bestvideo*+bestaudio/best"
    assert config.format_sort == "res"
    assert config.url == ""
    assert config.provider_url == "https://anime-sama.pw/"
    assert config.concurrent_downloads == {"fragment": 3, "video": 5}
    assert config.players_config.prefers == DEFAULT_PREFERS
    assert config.players_config.bans == []


def assert_kept_defaults(config: config_module.Config) -> None:
    """The six user keys at their packaged defaults."""
    assert config.prefer_languages == ["VOSTFR"]
    assert config.download_path == Path("~/Downloads/Anime-Sama").expanduser()
    assert config.episode_path == "{series}/{season}/{episode}"
    assert config.download is True
    assert config.show_players is False
    assert config.internal_player_command == ["mpv"]


def probe_current_template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """First launch in a probe dir; return the created file as a dict.

    This is how tests learn the current ``config_version`` (and the
    exact minimal shape) without hardcoding either.
    """
    probe_dir = tmp_path / "probe-config"
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(probe_dir),
    )
    monkeypatch.chdir(tmp_path)
    config_module.load_config()
    return read_user_toml(probe_dir / "config.toml")


def render_toml(data: dict) -> str:
    lines = []
    for key, value in data.items():
        if isinstance(value, bool):
            rendered = "true" if value else "false"
        elif isinstance(value, int):
            rendered = str(value)
        elif isinstance(value, (str, list)):
            rendered = json.dumps(value, ensure_ascii=False)
        else:  # pragma: no cover - guards the helper itself
            raise TypeError(f"cannot render {key}={value!r} as TOML")
        lines.append(f"{key} = {rendered}")
    return "\n".join(lines) + "\n"


def current_config_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **overrides: object
) -> str:
    """A hand-written config at the current version, with overrides."""
    template = probe_current_template(tmp_path, monkeypatch)
    template.update(overrides)
    return render_toml(template)


def old_version_value(current: object) -> object:
    if isinstance(current, int) and not isinstance(current, bool):
        return current - 1
    return "0" if current != "0" else "ancienne"


def freeze_backup_clock(monkeypatch: pytest.MonkeyPatch) -> str:
    # Pin the backup timestamp so same-second backup names are known
    # in advance; return the stamp used in the .bak names.
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            return cls(2026, 12, 23, 3, 41, 29, tzinfo=tz)

    monkeypatch.setattr(config_module, "datetime", FrozenDateTime)
    return FrozenDateTime.now().strftime("%Y%m%d-%H%M%S")


# --- internal_player_command parsing (kept from the previous suite) ---
# These files carry no config_version, so loading also migrates
# them; what is asserted here is the effective command.


def test_windows_path_with_spaces_is_one_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    command = load_player_command(
        tmp_path,
        monkeypatch,
        r"internal_player_command = 'C:\Program Files (x86)\mpvu\mpv.exe'",
    )

    assert command == [r"C:\Program Files (x86)\mpvu\mpv.exe"]


def test_windows_path_with_spaces_and_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    command = load_player_command(
        tmp_path,
        monkeypatch,
        r"internal_player_command = 'C:\Program Files\mpv.exe --fullscreen'",
    )

    assert command == [r"C:\Program Files\mpv.exe", "--fullscreen"]


def test_quoted_windows_path_with_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    command = load_player_command(
        tmp_path,
        monkeypatch,
        r"""internal_player_command = '"C:\Program Files\mpv.exe" --fullscreen'""",
    )

    assert command == [r"C:\Program Files\mpv.exe", "--fullscreen"]


def test_list_form_is_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    command = load_player_command(
        tmp_path,
        monkeypatch,
        'internal_player_command = ["mpv", "--profile=anime"]',
    )

    assert command == ["mpv", "--profile=anime"]


def test_string_with_argument_splits_program_and_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    command = load_player_command(
        tmp_path,
        monkeypatch,
        'internal_player_command = "mpv --profile=anime"',
    )

    assert command == ["mpv", "--profile=anime"]


def test_plain_program_name_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    command = load_player_command(
        tmp_path,
        monkeypatch,
        'internal_player_command = "mpv"',
    )

    assert command == ["mpv"]


def test_empty_string_gives_empty_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    command = load_player_command(
        tmp_path,
        monkeypatch,
        'internal_player_command = ""',
    )

    assert command == []


def test_quoted_argument_value_stays_one_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    command = load_player_command(
        tmp_path,
        monkeypatch,
        """internal_player_command = 'mpv --title="a b"'""",
    )

    assert command == ["mpv", "--title=a b"]


def test_apostrophe_inside_a_word_stays_literal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    command = load_player_command(
        tmp_path,
        monkeypatch,
        """internal_player_command = "mpv --title=l'episode" """.strip(),
    )

    assert command == ["mpv", "--title=l'episode"]


def test_quoted_words_group_into_one_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    command = load_player_command(
        tmp_path,
        monkeypatch,
        """internal_player_command = 'mpv --title "a b"'""",
    )

    assert command == ["mpv", "--title", "a b"]


def test_unbalanced_quote_is_a_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    with pytest.raises(config_module.ConfigError, match="internal_player_command"):
        load_player_command(
            tmp_path,
            monkeypatch,
            "internal_player_command = '\"mpv'",
        )


# --- Normalization helpers load_config orchestrates ---


def test_normalize_languages_maps_vo_and_drops_unknown(caplog):
    languages = config_module._normalize_languages(["VO", "VF", "XX"])

    assert languages == ["VOSTFR", "VF"]
    assert "XX" in caplog.text


def test_normalize_languages_empty_is_a_clear_error():
    with pytest.raises(config_module.ConfigError, match="prefer_languages"):
        config_module._normalize_languages([])


def test_normalize_player_command_none_gives_empty():
    assert config_module._normalize_player_command(None) == []


def test_normalize_player_command_list_passes_through():
    assert config_module._normalize_player_command(["mpv", "--fs"]) == ["mpv", "--fs"]


def test_normalize_player_command_string_uses_player_parsing():
    command = config_module._normalize_player_command(
        r"C:\Program Files\mpv.exe --fullscreen"
    )

    assert command == [r"C:\Program Files\mpv.exe", "--fullscreen"]


def test_normalize_download_path_defaults_to_downloads_anime_sama(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        config_module, "user_downloads_dir", lambda: str(tmp_path / "Downloads")
    )

    assert config_module._normalize_download_path(None) == (
        tmp_path / "Downloads" / "Anime-Sama"
    )
    assert config_module._normalize_download_path("") == (
        tmp_path / "Downloads" / "Anime-Sama"
    )


def test_normalize_download_path_expands_user_home():
    assert (
        config_module._normalize_download_path("~/Anime")
        == Path("~/Anime").expanduser()
    )


def test_normalize_episode_path_fixes_serie_spelling():
    assert config_module._normalize_episode_path("{serie}/{season}") == (
        "{series}/{season}"
    )
    assert config_module._normalize_episode_path("{series}/{episode}") == (
        "{series}/{episode}"
    )


def test_load_config_ignores_local_player_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # A ./config.toml dropped in the working directory must never be
    # read: it could set internal_player_command and get an arbitrary
    # program launched just by running the CLI from that folder.
    local_file = tmp_path / "config.toml"
    local_file.write_text(
        'internal_player_command = "evil-program"\n', encoding="utf-8"
    )
    system_dir = tmp_path / "system-config"
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )
    monkeypatch.chdir(tmp_path)

    config = config_module.load_config()

    assert config.internal_player_command == ["mpv"]
    assert local_file.read_text(encoding="utf-8") == (
        'internal_player_command = "evil-program"\n'
    )
    # First launch created the minimal file in the system dir only.
    assert_minimal_user_file(system_dir / "config.toml")
    assert_no_backup(system_dir / "config.toml")


def test_load_config_applies_migrations_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = (
        'prefer_languages = ["VO", "ZZ"]\n'
        'episode_path = "{serie}/{episode}"\n'
        'download_path = ""\n'
    )
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)
    monkeypatch.setattr(
        config_module, "user_downloads_dir", lambda: str(tmp_path / "Downloads")
    )

    config = config_module.load_config()

    assert config.prefer_languages == ["VOSTFR"]
    assert config.episode_path == "{series}/{episode}"
    assert config.download_path == tmp_path / "Downloads" / "Anime-Sama"
    assert_single_backup(system_file, toml_text.encode("utf-8"))
    assert_minimal_user_file(system_file)


# --- Migration of an old (pre-version) config file ---

# A complete old file: every key, with personal values everywhere,
# including in the keys v2 removes from the user file.
OLD_COMPLETE_CONFIG = r"""# my settings
prefer_languages = ["VF", "VOSTFR"]
download_path = "O:\\Streaming\\Animes"
episode_path = "{series}/S{season}E{episode}"
download = false
show_players = true
max_retry_time = 42
format = "worst"
format_sort = "res,br"
internal_player_command = "C:\\Program Files (x86)\\mpvu\\mpv.exe"
url = "https://example.invalid/"
provider_url = "https://example.invalid/provider/"

[concurrent_downloads]
fragment = 7
video = 9

[players_hostname]
prefers = ["sibnet.ru"]
bans = ["sendvid.com"]
"""


def test_old_complete_config_is_migrated_to_minimal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    system_file = write_system_config(tmp_path, monkeypatch, OLD_COMPLETE_CONFIG)

    config = config_module.load_config()

    # The old file survives byte-identical in the dated backup.
    assert_single_backup(system_file, OLD_COMPLETE_CONFIG.encode("utf-8"))
    # The rewritten file is minimal, with the six values preserved.
    data = assert_minimal_user_file(system_file)
    assert data["prefer_languages"] == ["VF", "VOSTFR"]
    assert data["download_path"] == r"O:\Streaming\Animes"
    assert data["episode_path"] == "{series}/S{season}E{episode}"
    assert data["download"] is False
    assert data["show_players"] is True
    player = r"C:\Program Files (x86)\mpvu\mpv.exe"
    assert data["internal_player_command"] in (player, [player])
    # Removed keys and their personal values are gone from the file.
    migrated_text = system_file.read_text(encoding="utf-8")
    for removed in (
        "max_retry_time",
        "format",
        "provider_url",
        "concurrent_downloads",
        "players_hostname",
        "worst",
        "sibnet.ru",
        "example.invalid",
    ):
        assert removed not in migrated_text
    # Effective config: personal user values, memory defaults for
    # everything removed (the old personal values do not leak).
    assert config.prefer_languages == ["VF", "VOSTFR"]
    assert str(config.download_path) == r"O:\Streaming\Animes"
    assert config.episode_path == "{series}/S{season}E{episode}"
    assert config.download is False
    assert config.show_players is True
    assert config.internal_player_command == [player]
    assert_memory_defaults(config)


def test_migration_is_one_shot_second_load_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    system_file = write_system_config(tmp_path, monkeypatch, OLD_COMPLETE_CONFIG)
    config_module.load_config()
    migrated_bytes = system_file.read_bytes()
    os.utime(system_file, (OLD_MTIME, OLD_MTIME))

    config = config_module.load_config()

    # Already at the current version: no rewrite, no second backup.
    assert system_file.read_bytes() == migrated_bytes
    assert system_file.stat().st_mtime_ns == OLD_MTIME * 1_000_000_000
    assert_single_backup(system_file, OLD_COMPLETE_CONFIG.encode("utf-8"))
    assert config.download is False
    assert_memory_defaults(config)


def test_old_config_version_is_migrated_to_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    template = probe_current_template(tmp_path, monkeypatch)
    assert set(template) == USER_KEYS
    current_version = template["config_version"]
    old_text = render_toml(
        {
            **template,
            "config_version": old_version_value(current_version),
            "download": False,
            "download_path": r"O:\Streaming\Animes",
        }
    )
    system_file = write_system_config(tmp_path, monkeypatch, old_text)

    config = config_module.load_config()

    assert_single_backup(system_file, old_text.encode("utf-8"))
    data = assert_minimal_user_file(system_file)
    assert data["config_version"] == current_version
    assert data["download"] is False
    assert data["download_path"] == r"O:\Streaming\Animes"
    assert config.download is False
    assert_memory_defaults(config)


def test_newer_config_version_is_read_but_never_downgraded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
):
    template = probe_current_template(tmp_path, monkeypatch)
    current_version = template["config_version"]
    if not isinstance(current_version, int) or isinstance(current_version, bool):
        pytest.skip("newer-version handling only applies to int versions")
    newer_version = current_version + 1
    newer_text = render_toml(
        {
            **template,
            "config_version": newer_version,
            "download": False,
            "download_path": r"O:\Streaming\Animes",
            # A key only the newer version knows: rewriting the file
            # at the older version would silently drop it.
            "future_setting": "keep-me",
        }
    )
    system_file = write_system_config(tmp_path, monkeypatch, newer_text)
    os.utime(system_file, (OLD_MTIME, OLD_MTIME))

    with caplog.at_level(logging.WARNING):
        config = config_module.load_config()

    # Known settings are read, but the file is left strictly
    # untouched: no downgrade rewrite, no backup.
    assert config.download is False
    assert str(config.download_path) == r"O:\Streaming\Animes"
    assert_memory_defaults(config)
    assert system_file.read_bytes() == newer_text.encode("utf-8")
    assert system_file.stat().st_mtime_ns == OLD_MTIME * 1_000_000_000
    assert_no_backup(system_file)
    assert f"config_version {newer_version}" in caplog.text
    assert "newer" in caplog.text


def test_backup_counter_skips_backups_from_the_same_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    stamp = freeze_backup_clock(monkeypatch)
    # No config_version: loading migrates, which backs the file up.
    old_text = "download = false\n"
    system_file = write_system_config(tmp_path, monkeypatch, old_text)
    first = system_file.with_name(f"config.toml.bak-{stamp}")
    second = system_file.with_name(f"config.toml.bak-{stamp}-1")
    first.write_bytes(b"first backup")
    second.write_bytes(b"second backup")

    config = config_module.load_config()

    # The counter moves past both same-second backups instead of
    # overwriting either of them.
    third = system_file.with_name(f"config.toml.bak-{stamp}-2")
    assert third.read_bytes() == old_text.encode("utf-8")
    assert first.read_bytes() == b"first backup"
    assert second.read_bytes() == b"second backup"
    assert sorted(p.name for p in system_file.parent.iterdir()) == sorted(
        [system_file.name, first.name, second.name, third.name]
    )
    assert config.download is False
    assert_minimal_user_file(system_file)


def test_backup_counter_does_not_follow_a_dangling_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    stamp = freeze_backup_clock(monkeypatch)
    old_text = "download = false\n"
    system_file = write_system_config(tmp_path, monkeypatch, old_text)
    outside = tmp_path / "outside-target.toml"
    planted = system_file.with_name(f"config.toml.bak-{stamp}")
    try:
        planted.symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation is not permitted here")

    config = config_module.load_config()

    # Path.exists() is False for a dangling symlink, so a
    # check-then-write backup would follow it and write outside the
    # config directory. The counter must move on to -1 instead.
    assert not outside.exists()
    backup = system_file.with_name(f"config.toml.bak-{stamp}-1")
    assert backup.read_bytes() == old_text.encode("utf-8")
    assert planted.is_symlink()
    assert config.download is False


@pytest.mark.parametrize(
    ("toml_text", "preserved", "expected_command"),
    [
        pytest.param(
            'download_path = "O:\\\\Streaming\\\\Animes"\ndownload = false\n',
            {"download_path": r"O:\Streaming\Animes", "download": False},
            ["mpv"],
            id="path-and-download-only",
        ),
        pytest.param("", {}, ["mpv"], id="empty-file"),
        pytest.param(
            'prefer_languages = ["VF"]\n'
            'internal_player_command = ["mpv", "--fullscreen"]\n',
            {"prefer_languages": ["VF"]},
            ["mpv", "--fullscreen"],
            id="languages-and-list-command",
        ),
    ],
)
def test_incomplete_old_config_is_completed_by_migration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    toml_text: str,
    preserved: dict,
    expected_command: list[str],
):
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config = config_module.load_config()

    assert_single_backup(system_file, toml_text.encode("utf-8"))
    data = assert_minimal_user_file(system_file)
    for key, value in preserved.items():
        assert data[key] == value
    # Missing user keys fall back to their defaults, in the file's
    # completed shape and in the effective config alike.
    assert config.prefer_languages == preserved.get("prefer_languages", ["VOSTFR"])
    assert config.episode_path == "{series}/{season}/{episode}"
    assert config.download == preserved.get("download", True)
    assert config.show_players is False
    assert config.internal_player_command == expected_command
    if "download_path" in preserved:
        assert str(config.download_path) == preserved["download_path"]
    else:
        assert config.download_path == Path("~/Downloads/Anime-Sama").expanduser()
    assert_memory_defaults(config)


def test_corrupt_config_is_backed_up_and_replaced_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
):
    # Single backslashes in a TOML basic string are invalid escapes:
    # the file cannot be parsed at all.
    toml_text = 'download_path = "O:\\Streaming\\Animes"\n'
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    with caplog.at_level(logging.WARNING):
        config = config_module.load_config()

    # A warning is emitted, the corrupt bytes are kept in the dated
    # backup, and the clean minimal default takes their place.
    assert any(record.levelno >= logging.WARNING for record in caplog.records)
    assert_single_backup(system_file, toml_text.encode("utf-8"))
    data = assert_minimal_user_file(system_file)
    assert data["prefer_languages"] == ["VOSTFR"]
    assert data["episode_path"] == "{series}/{season}/{episode}"
    assert data["download"] is True
    assert data["show_players"] is False
    assert_kept_defaults(config)
    assert_memory_defaults(config)

    # The replacement is at the current version: loading again
    # rewrites nothing and creates no second backup.
    clean_bytes = system_file.read_bytes()
    os.utime(system_file, (OLD_MTIME, OLD_MTIME))
    config_module.load_config()
    assert system_file.read_bytes() == clean_bytes
    assert system_file.stat().st_mtime_ns == OLD_MTIME * 1_000_000_000
    assert_single_backup(system_file, toml_text.encode("utf-8"))


# --- First launch and already-current files ---


def test_first_launch_creates_the_minimal_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    system_dir = tmp_path / "system-config"
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)

    config = config_module.load_config()

    system_file = system_dir / "config.toml"
    data = assert_minimal_user_file(system_file)
    assert_no_backup(system_file)
    assert data["prefer_languages"] == ["VOSTFR"]
    assert data["episode_path"] == "{series}/{season}/{episode}"
    assert data["download"] is True
    assert data["show_players"] is False
    assert data["download_path"] in ("~/Downloads/Anime-Sama", "")
    assert data["internal_player_command"] in ("mpv", ["mpv"])
    assert_kept_defaults(config)
    assert_memory_defaults(config)

    # Second launch: the file is current, nothing is rewritten.
    created_bytes = system_file.read_bytes()
    os.utime(system_file, (OLD_MTIME, OLD_MTIME))
    config_module.load_config()
    assert system_file.read_bytes() == created_bytes
    assert system_file.stat().st_mtime_ns == OLD_MTIME * 1_000_000_000
    assert_no_backup(system_file)


def test_already_current_config_is_never_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    template = probe_current_template(tmp_path, monkeypatch)
    assert set(template) == USER_KEYS
    toml_text = render_toml(
        {
            **template,
            "prefer_languages": ["VF"],
            "download_path": r"O:\Streaming\Animes",
            "download": False,
        }
    )
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)
    os.utime(system_file, (OLD_MTIME, OLD_MTIME))

    config = config_module.load_config()

    assert system_file.read_bytes() == toml_text.encode("utf-8")
    assert system_file.stat().st_mtime_ns == OLD_MTIME * 1_000_000_000
    assert_no_backup(system_file)
    assert config.prefer_languages == ["VF"]
    assert str(config.download_path) == r"O:\Streaming\Animes"
    assert config.download is False
    assert_memory_defaults(config)


def test_memory_defaults_apply_when_removed_keys_are_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    system_file = write_system_config(tmp_path, monkeypatch, "download = true\n")

    config = config_module.load_config()

    assert_minimal_user_file(system_file)
    assert_kept_defaults(config)
    assert_memory_defaults(config)


@pytest.mark.parametrize(
    "toml_text",
    [
        pytest.param(
            '[players_hostname]\nprefers = ["sibnet.ru"]\nbans = ["sendvid.com"]\n',
            id="players-section",
        ),
        pytest.param(
            "[players_hostname]\nprefers = []\nbans = []\n",
            id="explicit-empty-prefers",
        ),
        pytest.param(
            'players_hostname = {prefers = ["sibnet.ru"], bans = ["sendvid.com"]}\n',
            id="inline-players-table",
        ),
        pytest.param(
            "[concurrent_downloads]\nfragment = 7\nvideo = 9\n",
            id="concurrent-downloads-section",
        ),
        pytest.param(
            "max_retry_time = 42\n"
            'format = "worst"\n'
            'format_sort = "res,br"\n'
            'url = "https://example.invalid/"\n'
            'provider_url = "https://example.invalid/provider/"\n',
            id="removed-scalar-keys",
        ),
        pytest.param(
            'max_retry_time = "abc"\n'
            "format = 5\n"
            '[concurrent_downloads]\nvideo = "9"\n'
            '[players_hostname]\nprefers = "sibnet.ru"\n',
            id="wrongly-typed-removed-keys",
        ),
        pytest.param(
            '[players_hostname]\nprefers = ["sibnet.ru"]\nepisode_path = "{series}"\n',
            id="episode-path-inside-players-table",
        ),
    ],
)
def test_removed_keys_are_dropped_and_defaults_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, toml_text: str
):
    # Whatever shape the removed keys take in an old file, migration
    # drops them (the backup keeps them) and the memory defaults
    # apply. An explicit prefers = [] no longer means "no
    # preference": the key itself is gone.
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config = config_module.load_config()

    assert_single_backup(system_file, toml_text.encode("utf-8"))
    assert_minimal_user_file(system_file)
    assert config.episode_path == "{series}/{season}/{episode}"
    assert_memory_defaults(config)


def test_unknown_key_in_old_config_is_dropped_by_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = "mystery_key = 42\ndownload = false\n"
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config = config_module.load_config()

    assert_single_backup(system_file, toml_text.encode("utf-8"))
    data = assert_minimal_user_file(system_file)
    assert data["download"] is False
    assert "mystery_key" not in system_file.read_text(encoding="utf-8")
    assert config.download is False
    assert_memory_defaults(config)


def test_crlf_old_config_backup_keeps_crlf_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = 'download_path = "O:\\\\Streaming\\\\Animes"\r\ndownload = false\r\n'
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config = config_module.load_config()

    assert_single_backup(system_file, toml_text.encode("utf-8"))
    data = assert_minimal_user_file(system_file)
    assert data["download_path"] == r"O:\Streaming\Animes"
    assert data["download"] is False
    assert config.download is False


def test_multiline_player_command_survives_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # A "[...]" line inside a string value is content, not a header;
    # the migrated file must still parse and keep the command.
    toml_text = 'internal_player_command = """mpv\n[not-a-section]\n--flag"""\n'
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config = config_module.load_config()

    assert_single_backup(system_file, toml_text.encode("utf-8"))
    assert_minimal_user_file(system_file)
    assert config.internal_player_command == ["mpv", "[not-a-section]", "--flag"]


# --- Value types of the six user keys are validated at load ---
# A wrongly typed value (``download = "false"`` is truthy) must fail
# at load, naming the field. In an already-current file the error
# leaves the file strictly untouched: no rewrite, no backup.


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        pytest.param({"download": "false"}, "download", id="download-string"),
        pytest.param({"download": 1}, "download", id="download-int"),
        pytest.param(
            {"show_players": "false"}, "show_players", id="show-players-string"
        ),
        pytest.param(
            {"prefer_languages": "VOSTFR"},
            "prefer_languages",
            id="languages-string",
        ),
        pytest.param(
            {"prefer_languages": [5]}, "prefer_languages", id="languages-int-item"
        ),
        pytest.param(
            {"prefer_languages": []}, "prefer_languages", id="languages-empty"
        ),
        pytest.param(
            {"prefer_languages": ["XX"]},
            "prefer_languages",
            id="languages-none-valid",
        ),
        pytest.param({"download_path": 5}, "download_path", id="download-path-int"),
        pytest.param({"episode_path": 5}, "episode_path", id="episode-path-int"),
        pytest.param(
            {"episode_path": "{ep}"}, "episode_path", id="episode-path-bad-slot"
        ),
        pytest.param(
            {"episode_path": "{series:>100000000}"},
            "episode_path",
            id="episode-path-format-spec",
        ),
        pytest.param(
            {"episode_path": "{series!r}"},
            "episode_path",
            id="episode-path-conversion",
        ),
        pytest.param(
            {"internal_player_command": 123},
            "internal_player_command",
            id="player-command-int",
        ),
        pytest.param(
            {"internal_player_command": [123]},
            "internal_player_command",
            id="player-command-int-item",
        ),
    ],
)
def test_wrong_value_types_in_current_config_are_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict,
    field: str,
):
    toml_text = current_config_text(tmp_path, monkeypatch, **overrides)
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)
    os.utime(system_file, (OLD_MTIME, OLD_MTIME))

    with pytest.raises(config_module.ConfigError, match=field):
        config_module.load_config()

    assert system_file.read_bytes() == toml_text.encode("utf-8")
    assert system_file.stat().st_mtime_ns == OLD_MTIME * 1_000_000_000
    assert_no_backup(system_file)


@pytest.mark.parametrize(
    ("toml_text", "field"),
    [
        pytest.param('download = "false"\n', "download", id="download-string"),
        pytest.param('show_players = "false"\n', "show_players", id="show-string"),
        pytest.param(
            'prefer_languages = "VOSTFR"\n',
            "prefer_languages",
            id="languages-string",
        ),
        pytest.param(
            "internal_player_command = 123\n",
            "internal_player_command",
            id="player-command-int",
        ),
        pytest.param(
            'episode_path = "{ep}"\n', "episode_path", id="episode-path-bad-slot"
        ),
    ],
)
def test_wrong_value_types_in_old_config_are_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    toml_text: str,
    field: str,
):
    # Migration keeps the six user values; a wrongly typed one is an
    # error, not silently replaced by the default.
    write_system_config(tmp_path, monkeypatch, toml_text)

    with pytest.raises(config_module.ConfigError, match=field):
        config_module.load_config()


def test_download_string_false_error_names_expected_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = current_config_text(tmp_path, monkeypatch, download="false")
    write_system_config(tmp_path, monkeypatch, toml_text)

    with pytest.raises(config_module.ConfigError, match="download.*boolean"):
        config_module.load_config()


def test_episode_path_error_lists_available_placeholders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    write_system_config(tmp_path, monkeypatch, 'episode_path = "{ep}"\n')

    with pytest.raises(config_module.ConfigError, match=r"episode_path.*\{series\}"):
        config_module.load_config()


def test_episode_path_with_all_placeholders_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    episode_path = "{series}/{season}/{episode}{release_year_parentheses}"
    write_system_config(tmp_path, monkeypatch, f'episode_path = "{episode_path}"\n')

    config = config_module.load_config()

    assert config.episode_path == episode_path


def test_unknown_key_in_current_config_warns_and_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
):
    # A typo (prefer_language) must not silently fall back to the
    # default: the unknown key is named in a warning and ignored.
    toml_text = current_config_text(tmp_path, monkeypatch, prefer_language=["VF"])
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        config = config_module.load_config()
    assert "prefer_language" in caplog.text
    assert config.prefer_languages == ["VOSTFR"]
    assert system_file.read_bytes() == toml_text.encode("utf-8")
