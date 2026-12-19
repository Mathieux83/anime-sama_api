"""Config loading: ``internal_player_command`` parsing.

The seam under test is ``load_config`` reading a user ``config.toml``
merged over the packaged defaults. A string command must survive
Windows paths containing spaces; the TOML list form passes through.
"""

from pathlib import Path

import pytest

from anime_sama_api.cli import config as config_module


def load_player_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, toml_line: str
) -> list[str]:
    (tmp_path / "config.toml").write_text(toml_line + "\n", encoding="utf-8")
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(tmp_path / "system-config"),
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


def test_load_user_config_prefers_local_file_over_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    default_file = tmp_path / "packaged" / "config.toml"
    default_file.parent.mkdir()
    default_file.write_text('url = "default"\n', encoding="utf-8")
    (tmp_path / "config.toml").write_text('url = "local"\n', encoding="utf-8")
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(tmp_path / "system-config"),
    )
    monkeypatch.chdir(tmp_path)

    user_data = config_module._load_user_config(default_file)

    assert user_data == {"url": "local"}


def test_load_user_config_falls_back_to_system_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    default_file = tmp_path / "packaged" / "config.toml"
    default_file.parent.mkdir()
    default_file.write_text('url = "default"\n', encoding="utf-8")
    system_dir = tmp_path / "system-config"
    system_dir.mkdir()
    (system_dir / "config.toml").write_text('url = "system"\n', encoding="utf-8")
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(system_dir),
    )
    monkeypatch.chdir(tmp_path)

    user_data = config_module._load_user_config(default_file)

    assert user_data == {"url": "system"}


def test_load_config_applies_migrations_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "config.toml").write_text(
        'prefer_languages = ["VO", "ZZ"]\n'
        'episode_path = "{serie}/{episode}"\n'
        'download_path = ""\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        config_module,
        "user_config_dir",
        lambda *args, **kwargs: str(tmp_path / "system-config"),
    )
    monkeypatch.setattr(
        config_module, "user_downloads_dir", lambda: str(tmp_path / "Downloads")
    )
    monkeypatch.chdir(tmp_path)

    config = config_module.load_config()

    assert config.prefer_languages == ["VOSTFR"]
    assert config.episode_path == "{series}/{episode}"
    assert config.download_path == tmp_path / "Downloads" / "Anime-Sama"
