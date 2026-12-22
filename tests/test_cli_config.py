"""Config loading: ``internal_player_command`` parsing.

The seam under test is ``load_config`` reading a user ``config.toml``
merged over the packaged defaults. A string command must survive
Windows paths containing spaces; the TOML list form passes through.

The managed-key sync at the same seam must be strictly additive: it
adds missing managed keys with their packaged defaults and never
rewrites or deletes a value the user already set. The tests at the
bottom of this file assert the system config file's content after
``load_config()``, not only the returned ``Config``.
"""

import os
import tomllib
from pathlib import Path

import pytest

from anime_sama_api.cli import config as config_module


def load_player_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, toml_line: str
) -> list[str]:
    system_dir = tmp_path / "system-config"
    system_dir.mkdir()
    (system_dir / "config.toml").write_text(toml_line + "\n", encoding="utf-8")
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )
    monkeypatch.chdir(tmp_path)
    return config_module.load_config().internal_player_command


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


@pytest.mark.parametrize(
    "toml_line",
    [
        "internal_player_command = 123",
        "internal_player_command = [123]",
        'max_retry_time = "abc"',
    ],
)
def test_wrongly_typed_values_are_config_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, toml_line: str
):
    with pytest.raises(config_module.ConfigError):
        load_player_command(tmp_path, monkeypatch, toml_line)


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


# --- Extracted helpers: each normalization step load_config orchestrates ---


def test_normalize_languages_maps_vo_and_drops_unknown(caplog):
    languages = config_module._normalize_languages(["VO", "VF", "XX"])

    assert languages == ["VOSTFR", "VF"]
    assert "XX" in caplog.text


def test_normalize_languages_empty_stays_empty():
    assert config_module._normalize_languages([]) == []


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


def test_extract_players_config_consumes_hostname_and_legacy_keys():
    config_dict = {
        "players_hostname": {"prefers": ["a.example"], "bans": ["b.example"]},
        "players": {"prefers": ["legacy.example"]},
        "url": "https://example.invalid/",
    }

    players = config_module._extract_players_config(config_dict)

    assert players.prefers == ["a.example"]
    assert players.bans == ["b.example"]
    assert "players_hostname" not in config_dict
    assert "players" not in config_dict
    assert config_dict["url"] == "https://example.invalid/"


def test_extract_players_config_defaults_when_section_missing():
    players = config_module._extract_players_config({})

    assert players.prefers == []
    assert players.bans == []


def test_load_user_config_ignores_local_file_in_current_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # A ./config.toml dropped in the working directory must never be
    # read: it could set internal_player_command and get an arbitrary
    # program launched just by running the CLI from that folder.
    (tmp_path / "config.toml").write_text('url = "local"\n', encoding="utf-8")
    system_dir = tmp_path / "system-config"
    system_dir.mkdir()
    (system_dir / "config.toml").write_text('url = "system"\n', encoding="utf-8")
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )
    monkeypatch.chdir(tmp_path)

    user_data = config_module._load_user_config()

    assert user_data == {"url": "system"}


def test_load_config_ignores_local_player_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "config.toml").write_text(
        'internal_player_command = "evil-program"\n', encoding="utf-8"
    )
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(tmp_path / "system-config"),
    )
    monkeypatch.chdir(tmp_path)

    assert config_module.load_config().internal_player_command == ["mpv"]


def test_load_user_config_reads_system_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    system_dir = tmp_path / "system-config"
    system_dir.mkdir()
    (system_dir / "config.toml").write_text('url = "system"\n', encoding="utf-8")
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )
    monkeypatch.chdir(tmp_path)

    user_data = config_module._load_user_config()

    assert user_data == {"url": "system"}


def test_load_config_applies_migrations_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    system_dir = tmp_path / "system-config"
    system_dir.mkdir()
    (system_dir / "config.toml").write_text(
        'prefer_languages = ["VO", "ZZ"]\n'
        'episode_path = "{serie}/{episode}"\n'
        'download_path = ""\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )
    monkeypatch.setattr(
        config_module, "user_downloads_dir", lambda: str(tmp_path / "Downloads")
    )
    monkeypatch.chdir(tmp_path)

    config = config_module.load_config()

    assert config.prefer_languages == ["VOSTFR"]
    assert config.episode_path == "{series}/{episode}"
    assert config.download_path == tmp_path / "Downloads" / "Anime-Sama"


# --- Managed-key sync: strictly additive, user values are never rewritten ---

DEFAULT_PREFERS = [
    "ansembed.net",
    "uqload.vc",
    "jamespatterncamera.com",
    "sendvid.com",
    "sibnet.ru",
]

CUSTOM_CONFIG = """# my settings, do not touch
prefer_languages = ["VOSTFR"]
download_path = "O:\\\\Streaming\\\\Animes"
episode_path = "{series}/{season}/{episode}"
download = false
show_players = true
max_retry_time = 1024
format = "worst"
format_sort = "res,br"
internal_player_command = "C:\\\\Program Files (x86)\\\\mpvu\\\\mpv.exe"
url = ""
provider_url = "https://anime-sama.pw/"

[concurrent_downloads]
fragment = 3
video = 5

[players_hostname]
prefers = ["sibnet.ru"]
bans = ["sendvid.com"]
"""


def write_system_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, toml_text: str
) -> Path:
    """Put ``toml_text`` in the system config dir and load from there.

    The system file is the one read (and the one the sync may
    write); the working directory is an empty folder.
    Written as bytes so the fixture is byte-identical on every
    platform: text mode would translate ``\n`` to ``\r\n`` on
    Windows, corrupting the CRLF fixture into ``\r\r\n`` and
    breaking the byte-exact assertions.
    """
    system_dir = tmp_path / "system-config"
    system_dir.mkdir()
    system_file = system_dir / "config.toml"
    system_file.write_bytes(toml_text.encode("utf-8"))
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)
    return system_file


def test_custom_user_config_survives_load_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    system_file = write_system_config(tmp_path, monkeypatch, CUSTOM_CONFIG)
    old_mtime = 1_700_000_000
    os.utime(system_file, (old_mtime, old_mtime))

    config = config_module.load_config()

    assert system_file.read_text(encoding="utf-8") == CUSTOM_CONFIG
    assert system_file.stat().st_mtime_ns == old_mtime * 1_000_000_000
    assert str(config.download_path) == r"O:\Streaming\Animes"
    assert config.download is False
    assert config.show_players is True
    assert config.format == "worst"
    assert config.format_sort == "res,br"
    assert config.internal_player_command == [r"C:\Program Files (x86)\mpvu\mpv.exe"]
    assert config.provider_url == "https://anime-sama.pw/"
    assert config.players_config.prefers == ["sibnet.ru"]
    assert config.players_config.bans == ["sendvid.com"]


def test_key_after_players_section_is_kept_and_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # A key written after [players_hostname] belongs to that table in
    # TOML. The sync must not delete the line to hide the problem:
    # the file stays intact and the load reports the misplaced key.
    toml_text = (
        'download_path = "O:\\\\Streaming\\\\Animes"\n'
        'format = "bestvideo*+bestaudio/best"\n'
        'format_sort = "res"\n'
        "\n"
        "[players_hostname]\n"
        'prefers = ["sibnet.ru"]\n'
        "bans = []\n"
        'episode_path = "{series}"\n'
    )
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    with pytest.raises(config_module.ConfigError, match="episode_path"):
        config_module.load_config()

    assert system_file.read_text(encoding="utf-8") == toml_text


def test_missing_managed_keys_are_added_with_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = (
        'download_path = "O:\\\\Streaming\\\\Animes"\n'
        'format = "worst"\n'
        "\n"
        "[players_hostname]\n"
        'prefers = ["sibnet.ru"]\n'
    )
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config = config_module.load_config()

    data = tomllib.loads(system_file.read_text(encoding="utf-8"))
    assert data["format_sort"] == "res"
    assert data["format"] == "worst"
    assert data["download_path"] == r"O:\Streaming\Animes"
    assert data["players_hostname"] == {"prefers": ["sibnet.ru"], "bans": []}
    assert config.format == "worst"
    assert config.format_sort == "res"
    assert config.players_config.bans == []

    after_first_load = system_file.read_text(encoding="utf-8")
    config_module.load_config()
    assert system_file.read_text(encoding="utf-8") == after_first_load


def test_missing_players_section_and_top_level_keys_are_added(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = (
        'download_path = "O:\\\\Streaming\\\\Animes"\n'
        "\n"
        "[concurrent_downloads]\n"
        "fragment = 3\n"
        "video = 5\n"
    )
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config = config_module.load_config()

    data = tomllib.loads(system_file.read_text(encoding="utf-8"))
    assert data["format"] == "bestvideo*+bestaudio/best"
    assert data["format_sort"] == "res"
    assert data["concurrent_downloads"] == {"fragment": 3, "video": 5}
    assert data["players_hostname"] == {"prefers": DEFAULT_PREFERS, "bans": []}
    assert data["download_path"] == r"O:\Streaming\Animes"
    assert config.players_config.prefers == DEFAULT_PREFERS

    after_first_load = system_file.read_text(encoding="utf-8")
    config_module.load_config()
    assert system_file.read_text(encoding="utf-8") == after_first_load


def test_top_level_keys_are_added_before_a_leading_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = "[players_hostname]\nprefers = []\nbans = []\n"
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config_module.load_config()

    data = tomllib.loads(system_file.read_text(encoding="utf-8"))
    assert data["format"] == "bestvideo*+bestaudio/best"
    assert data["format_sort"] == "res"
    assert data["players_hostname"] == {"prefers": [], "bans": []}


def test_first_launch_creates_the_default_config(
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

    packaged_bytes = (Path(config_module.__file__).parent / "config.toml").read_bytes()
    assert (system_dir / "config.toml").read_bytes() == packaged_bytes
    assert config.download_path == Path("~/Downloads/Anime-Sama").expanduser()
    assert config.format == "bestvideo*+bestaudio/best"


def test_unknown_key_is_an_error_and_the_file_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = "mystery_key = 42\n" + CUSTOM_CONFIG
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    with pytest.raises(config_module.ConfigError, match="mystery_key"):
        config_module.load_config()

    assert system_file.read_text(encoding="utf-8") == toml_text


def test_invalid_value_type_is_an_error_and_valid_values_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = CUSTOM_CONFIG.replace("max_retry_time = 1024", 'max_retry_time = "abc"')
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    with pytest.raises(config_module.ConfigError, match="max_retry_time"):
        config_module.load_config()

    assert system_file.read_text(encoding="utf-8") == toml_text


def test_invalid_toml_is_an_error_and_the_file_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # Single backslashes in a TOML basic string are invalid escapes.
    toml_text = 'download_path = "O:\\Streaming\\Animes"\n'
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    with pytest.raises(config_module.ConfigError, match="Invalid config file"):
        config_module.load_config()

    assert system_file.read_text(encoding="utf-8") == toml_text


def test_crlf_config_keeps_its_lines_when_a_key_is_added(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = (
        'download_path = "O:\\\\Streaming\\\\Animes"\r\n'
        'format = "worst"\r\n'
        "\r\n"
        "[players_hostname]\r\n"
        'prefers = ["sibnet.ru"]\r\n'
        "bans = []\r\n"
    )
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config = config_module.load_config()

    # Assert on raw bytes: splitlines() would hide a lone-LF insertion.
    raw = system_file.read_bytes()
    assert b'format_sort = "res"\r\n' in raw
    assert b"\n" not in raw.replace(b"\r\n", b"")
    for original_line in toml_text.splitlines():
        assert original_line.encode("utf-8") + b"\r\n" in raw
    data = tomllib.loads(raw.decode("utf-8"))
    assert data["format_sort"] == "res"
    assert data["format"] == "worst"
    assert data["download_path"] == r"O:\Streaming\Animes"
    assert config.format == "worst"

    config_module.load_config()
    assert system_file.read_bytes() == raw


def test_multiline_basic_string_bracket_line_is_not_a_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # A "[...]" line inside a """...""" value is string content, not a
    # section header: the missing top-level key must be added outside
    # the string and the user's value must stay byte-identical.
    toml_text = (
        'format = "worst"\n'
        'internal_player_command = """mpv\n'
        "[not-a-section]\n"
        '--flag"""\n'
        "\n"
        "[players_hostname]\n"
        'prefers = ["sibnet.ru"]\n'
        "bans = []\n"
    )
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config = config_module.load_config()

    data = tomllib.loads(system_file.read_text(encoding="utf-8"))
    assert data["internal_player_command"] == "mpv\n[not-a-section]\n--flag"
    assert data["format_sort"] == "res"
    assert config.internal_player_command == ["mpv", "[not-a-section]", "--flag"]
    assert config.format_sort == "res"

    after_first_load = system_file.read_bytes()
    config_module.load_config()
    assert system_file.read_bytes() == after_first_load


def test_crlf_multiline_string_bracket_line_is_not_a_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # The multiline-string guard on a Windows CRLF file: the missing
    # key is added outside the string, every original line keeps its
    # CRLF bytes, and the inserted line uses CRLF too.
    toml_text = (
        'format = "worst"\r\n'
        'internal_player_command = """mpv\r\n'
        "[not-a-section]\r\n"
        '--flag"""\r\n'
        "\r\n"
        "[players_hostname]\r\n"
        'prefers = ["sibnet.ru"]\r\n'
        "bans = []\r\n"
    )
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config = config_module.load_config()

    raw = system_file.read_bytes()
    assert b'format_sort = "res"\r\n' in raw
    assert b"\n" not in raw.replace(b"\r\n", b"")
    for original_line in toml_text.splitlines():
        assert original_line.encode("utf-8") + b"\r\n" in raw
    data = tomllib.loads(raw.decode("utf-8"))
    assert data["internal_player_command"] == "mpv\n[not-a-section]\n--flag"
    assert data["format_sort"] == "res"
    assert config.internal_player_command == ["mpv", "[not-a-section]", "--flag"]

    config_module.load_config()
    assert system_file.read_bytes() == raw


def test_multiline_literal_string_players_line_does_not_attract_additions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # A "[players_hostname]" line inside a '''...''' value must not
    # receive the missing bans key; the real section below does.
    toml_text = (
        "episode_path = '''\n"
        "[players_hostname]\n"
        "'''\n"
        'format = "worst"\n'
        'format_sort = "res,br"\n'
        "\n"
        "[players_hostname]\n"
        'prefers = ["sibnet.ru"]\n'
    )
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config = config_module.load_config()

    data = tomllib.loads(system_file.read_text(encoding="utf-8"))
    assert data["episode_path"] == "[players_hostname]\n"
    assert data["players_hostname"] == {"prefers": ["sibnet.ru"], "bans": []}
    assert config.episode_path == "[players_hostname]\n"

    after_first_load = system_file.read_bytes()
    config_module.load_config()
    assert system_file.read_bytes() == after_first_load


@pytest.mark.parametrize(
    "header",
    ["[ players_hostname ]", '["players_hostname"]', "['players_hostname']"],
)
def test_players_header_valid_toml_forms_receive_missing_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, header: str
):
    toml_text = (
        'format = "worst"\n'
        'format_sort = "res,br"\n'
        "\n"
        f"{header}\n"
        'prefers = ["sibnet.ru"]\n'
    )
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config_module.load_config()

    data = tomllib.loads(system_file.read_text(encoding="utf-8"))
    assert data["players_hostname"] == {"prefers": ["sibnet.ru"], "bans": []}

    after_first_load = system_file.read_bytes()
    config_module.load_config()
    assert system_file.read_bytes() == after_first_load


def test_players_header_with_trailing_comment_receives_missing_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = (
        'format = "worst"\n'
        'format_sort = "res,br"\n'
        "\n"
        "[players_hostname] # mine\n"
        'prefers = ["sibnet.ru"]\n'
    )
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config_module.load_config()

    data = tomllib.loads(system_file.read_text(encoding="utf-8"))
    assert data["players_hostname"] == {"prefers": ["sibnet.ru"], "bans": []}


def test_complete_config_without_final_newline_is_not_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = CUSTOM_CONFIG.rstrip("\n")
    assert not toml_text.endswith("\n")
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)
    old_mtime = 1_700_000_000
    os.utime(system_file, (old_mtime, old_mtime))

    config_module.load_config()

    assert system_file.read_bytes() == toml_text.encode("utf-8")
    assert system_file.stat().st_mtime_ns == old_mtime * 1_000_000_000


def test_missing_key_added_when_file_has_no_final_newline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = 'download_path = "O:\\\\Streaming\\\\Animes"'
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)

    config_module.load_config()

    data = tomllib.loads(system_file.read_text(encoding="utf-8"))
    assert data["download_path"] == r"O:\Streaming\Animes"
    assert data["format"] == "bestvideo*+bestaudio/best"
    assert data["format_sort"] == "res"
    assert data["players_hostname"] == {"prefers": DEFAULT_PREFERS, "bans": []}

    after_first_load = system_file.read_bytes()
    config_module.load_config()
    assert system_file.read_bytes() == after_first_load


def test_empty_system_config_gets_managed_keys_and_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    system_file = write_system_config(tmp_path, monkeypatch, "")

    config = config_module.load_config()

    data = tomllib.loads(system_file.read_text(encoding="utf-8"))
    assert data["format"] == "bestvideo*+bestaudio/best"
    assert data["format_sort"] == "res"
    assert data["players_hostname"] == {"prefers": DEFAULT_PREFERS, "bans": []}
    assert config.format == "bestvideo*+bestaudio/best"

    after_first_load = system_file.read_bytes()
    config_module.load_config()
    assert system_file.read_bytes() == after_first_load


def test_inline_players_table_is_left_alone_and_defaults_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_text = (
        'format = "worst"\n'
        'format_sort = "res,br"\n'
        'players_hostname = {prefers = ["sibnet.ru"]}\n'
    )
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)
    old_mtime = 1_700_000_000
    os.utime(system_file, (old_mtime, old_mtime))

    config = config_module.load_config()

    assert system_file.read_text(encoding="utf-8") == toml_text
    assert system_file.stat().st_mtime_ns == old_mtime * 1_000_000_000
    assert config.players_config.prefers == ["sibnet.ru"]
    assert config.players_config.bans == []


@pytest.mark.parametrize(
    "invalid_line",
    ["mystery_key = 42", 'max_retry_time = "abc"'],
)
def test_invalid_config_with_missing_managed_key_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, invalid_line: str
):
    # Validation happens before the additive sync writes: a config
    # that fails to load must stay byte-identical even when a managed
    # key is also missing.
    toml_text = (
        invalid_line + "\n"
        'format = "worst"\n'
        "\n"
        "[players_hostname]\n"
        'prefers = ["sibnet.ru"]\n'
        "bans = []\n"
    )
    system_file = write_system_config(tmp_path, monkeypatch, toml_text)
    old_mtime = 1_700_000_000
    os.utime(system_file, (old_mtime, old_mtime))

    with pytest.raises(config_module.ConfigError):
        config_module.load_config()

    assert system_file.read_text(encoding="utf-8") == toml_text
    assert system_file.stat().st_mtime_ns == old_mtime * 1_000_000_000


def test_toml_value_serializes_non_bmp_and_specials_as_valid_toml():
    values = [
        "emoji \U0001f600",
        'quote " and backslash \\ and newline\nand tab\t',
        ["\U0001f600", "plain"],
        [],
    ]
    for value in values:
        parsed = tomllib.loads(f"key = {config_module._toml_value(value)}\n")
        assert parsed["key"] == value


# --- Value types are validated at load time (audit point 8) ---
# A wrongly typed value (``download = "false"``, ``video = "5"``)
# used to load fine and then misbehave or crash far from the config
# file; ``load_config`` must reject it immediately, naming the field.


def load_config_from_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, toml_text: str
) -> config_module.Config:
    (tmp_path / "config.toml").write_text(toml_text, encoding="utf-8")
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(tmp_path / "system-config"),
    )
    monkeypatch.chdir(tmp_path)
    return config_module.load_config()


@pytest.mark.parametrize(
    ("toml_text", "field"),
    [
        ('download = "false"\n', "download"),
        ("download = 1\n", "download"),
        ('show_players = "false"\n', "show_players"),
        ('max_retry_time = "1024"\n', "max_retry_time"),
        ("max_retry_time = true\n", "max_retry_time"),
        ("format = 5\n", "format"),
        ('format_sort = ["res"]\n', "format_sort"),
        ("url = 5\n", "url"),
        ("provider_url = true\n", "provider_url"),
        ('prefer_languages = "VOSTFR"\n', "prefer_languages"),
        ("prefer_languages = [5]\n", "prefer_languages"),
        ("download_path = 5\n", "download_path"),
        ("episode_path = 5\n", "episode_path"),
        ('episode_path = "{ep}"\n', "episode_path"),
        ('episode_path = "{series"\n', "episode_path"),
        ('episode_path = "{0}"\n', "episode_path"),
        ("concurrent_downloads = 5\n", "concurrent_downloads"),
        ('[concurrent_downloads]\nvideo = "5"\n', r"concurrent_downloads\.video"),
        (
            "[concurrent_downloads]\nfragment = true\n",
            r"concurrent_downloads\.fragment",
        ),
        ('players_hostname = "sibnet.ru"\n', "players_hostname"),
        (
            '[players_hostname]\nprefers = "sibnet.ru"\n',
            r"players_hostname\.prefers",
        ),
        ("[players_hostname]\nbans = [5]\n", r"players_hostname\.bans"),
        (
            '[players_hostname]\nprefer = ["sibnet.ru"]\n',
            r"players_hostname\.prefer\b",
        ),
    ],
)
def test_wrong_value_types_are_rejected_at_load(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    toml_text: str,
    field: str,
):
    with pytest.raises(config_module.ConfigError, match=field):
        load_config_from_toml(tmp_path, monkeypatch, toml_text)


def test_download_string_false_error_names_expected_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    with pytest.raises(config_module.ConfigError, match="download.*boolean"):
        load_config_from_toml(tmp_path, monkeypatch, 'download = "false"\n')


def test_episode_path_error_lists_available_placeholders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    with pytest.raises(config_module.ConfigError, match=r"episode_path.*\{series\}"):
        load_config_from_toml(tmp_path, monkeypatch, 'episode_path = "{ep}"\n')


def test_episode_path_with_all_placeholders_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    episode_path = "{series}/{season}/{episode}{release_year_parentheses}"
    config = load_config_from_toml(
        tmp_path, monkeypatch, f'episode_path = "{episode_path}"\n'
    )

    assert config.episode_path == episode_path
