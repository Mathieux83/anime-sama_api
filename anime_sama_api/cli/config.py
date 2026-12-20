# Config loading in three steps: read the packaged defaults, add any
# missing managed keys to the user config (existing user values are
# never rewritten), then merge user values over the defaults. The
# exported ``config`` singleton is lazy (see bottom).
import json
import logging
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from shutil import copy
from typing import TYPE_CHECKING, Any

# import platformdirs for config_dir and download_dir
from platformdirs import user_config_dir, user_downloads_dir

from anime_sama_api.langs import Lang, lang2ids

logger = logging.getLogger(__name__)


class ConfigError(ValueError):
    """A config file exists but cannot be parsed; the message names it."""


def _parse_toml(text: str, source: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid config file {source}: {exc}") from exc


def _load_toml(path: Path) -> dict[str, Any]:
    return _parse_toml(path.read_text(encoding="utf-8"), path)


_WINDOWS_DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]|^\\\\")
_WINDOWS_PROGRAM_END = re.compile(r"\.(?:exe|bat|cmd|com)(?=\s|$)", re.IGNORECASE)


def _split_command(text: str) -> list[str]:
    # Double quotes group words anywhere in a token (``--title="a b"``
    # stays one argument) and are removed; backslashes stay literal
    # so Windows paths survive. A single quote only opens quoting at
    # the start of a token or right after ``=``; elsewhere it is a
    # literal apostrophe (``--title=l'episode``). ``shlex`` with
    # posix=False only groups a quote that starts a token, hence this
    # small tokenizer.
    tokens: list[str] = []
    current: list[str] = []
    quote: str | None = None
    in_token = False
    for char in text:
        if quote is not None:
            if char == quote:
                quote = None
            else:
                current.append(char)
        elif char == '"' or (char == "'" and (not current or current[-1] == "=")):
            quote = char
            in_token = True
        elif char.isspace():
            if in_token:
                tokens.append("".join(current))
                current = []
                in_token = False
        else:
            current.append(char)
            in_token = True
    if quote is not None:
        raise ConfigError(
            f"Invalid internal_player_command {text!r}: No closing quotation"
        )
    if in_token:
        tokens.append("".join(current))
    return tokens


def _parse_player_command(command: str) -> list[str]:
    """Split a string ``internal_player_command`` into argv form.

    Plain commands split on whitespace (quotes group words). An
    unquoted Windows path keeps its spaces: the program runs up to
    its ``.exe``-style extension, or up to the first argument-looking
    token when the path has no such extension.
    """
    text = command.strip()
    if not text:
        return []
    if text[0] in "\"'":
        return _split_command(text)
    if _WINDOWS_DRIVE_PATH.match(text) or "\\" in text:
        program_end = _WINDOWS_PROGRAM_END.search(text)
        if program_end is not None:
            program, rest = text[: program_end.end()], text[program_end.end() :]
        else:
            first_argument = re.search(r"\s+(?=-)", text)
            if first_argument is None:
                return [text]
            program = text[: first_argument.start()]
            rest = text[first_argument.start() :]
        return [program.strip(), *_split_command(rest)]
    return _split_command(text)


# Managed keys are the technical options the sync guarantees exist in
# the user config: a missing one is added with its packaged default,
# a present one is never modified or removed, whatever its value.
MANAGED_KEYS = {
    "format",
    "format_sort",
    "players_hostname",
}


@dataclass(frozen=True)
class PlayersConfig:
    prefers: list[str] = field(default_factory=list)
    bans: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Config:
    prefer_languages: list[Lang]
    download_path: Path
    episode_path: str
    download: bool
    show_players: bool
    max_retry_time: int
    format: str
    format_sort: str
    internal_player_command: list[str]
    url: str
    provider_url: str
    players_config: PlayersConfig
    concurrent_downloads: dict[str, int]


_SECTION_HEADER = re.compile(r"^\s*\[")
_PLAYERS_SECTION_HEADER = re.compile(r"^\s*\[players_hostname\]\s*(?:#.*)?$")
_PLAYERS_SECTION = re.compile(r"(?ms)^\[players_hostname\].*?(?=^\[|\Z)")


def _toml_value(value: Any) -> str:
    """Serialize a packaged default as a TOML value (strings, lists)."""
    return json.dumps(value)


def _add_missing_managed_keys(
    user_text: str,
    user_data: dict[str, Any],
    default_text: str,
    default_data: dict[str, Any],
) -> str:
    """Return ``user_text`` with missing managed keys added.

    Additions only: a key already present keeps its exact line and
    nothing is removed, so customized ``format``/``format_sort``/
    ``[players_hostname]`` values survive. Top-level keys go before
    the first section header (appending them at end of file would
    put them inside the last table), missing ``prefers``/``bans`` go
    right after the ``[players_hostname]`` header, and a missing
    section is appended at end of file. Existing lines keep their
    exact bytes, CRLF included; inserted lines use the file's own
    line ending. Returns ``user_text`` unchanged when nothing is
    missing.
    """
    newline = "\r\n" if "\r\n" in user_text else "\n"
    lines = user_text.splitlines(keepends=True)
    if lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += newline

    top_level_additions = [
        f"{key} = {_toml_value(default_data[key])}{newline}"
        for key in ("format", "format_sort")
        if key not in user_data and key in default_data
    ]

    players_additions: list[str] = []
    append_section = False
    default_players = default_data.get("players_hostname")
    if "players_hostname" not in user_data:
        append_section = isinstance(default_players, dict)
    elif isinstance(user_data["players_hostname"], dict) and isinstance(
        default_players, dict
    ):
        players_additions = [
            f"{sub_key} = {_toml_value(default_players[sub_key])}{newline}"
            for sub_key in ("prefers", "bans")
            if sub_key not in user_data["players_hostname"]
            and sub_key in default_players
        ]

    if players_additions:
        header_index = next(
            (
                index
                for index, line in enumerate(lines)
                if _PLAYERS_SECTION_HEADER.match(line)
            ),
            None,
        )
        if header_index is None:
            # The section is defined inline (``players_hostname =
            # {...}``) or through dotted keys: there is no header to
            # insert under, and the missing sub-keys fall back to
            # their defaults in memory instead.
            players_additions = []
        else:
            lines[header_index + 1 : header_index + 1] = players_additions

    if top_level_additions:
        first_section = next(
            (index for index, line in enumerate(lines) if _SECTION_HEADER.match(line)),
            len(lines),
        )
        lines[first_section:first_section] = top_level_additions

    new_text = "".join(lines)

    if append_section:
        section_match = _PLAYERS_SECTION.search(default_text)
        if section_match is not None:
            section_text = newline.join(section_match.group(0).splitlines())
            if new_text and not new_text.endswith(newline * 2):
                new_text += newline
            new_text += section_text + newline

    return new_text


def sync_managed_config(
    default_config_file: Path,
    system_config_file: Path,
) -> None:
    """Add missing managed keys to the user's config.toml.

    The sync is strictly additive: a managed key (``format``,
    ``format_sort``, ``[players_hostname]``) absent from the user
    file is added with its packaged default, and a key already
    present is never modified or removed, so user customizations
    survive every load. The file is rewritten only when a key was
    actually added. On first launch (no user file yet), the
    packaged config is copied as-is.
    """

    default_text = default_config_file.read_text(encoding="utf-8")
    default_data = _parse_toml(default_text, default_config_file)

    # First launch: simply copy the packaged config
    if not system_config_file.exists():
        system_config_file.parent.mkdir(parents=True, exist_ok=True)
        system_config_file.write_text(default_text, encoding="utf-8")
        logger.info("Default config created at %s", system_config_file)
        return

    user_text = system_config_file.read_text(encoding="utf-8")
    user_data = _parse_toml(user_text, system_config_file)

    new_text = _add_missing_managed_keys(
        user_text, user_data, default_text, default_data
    )
    if new_text == user_text:
        return

    # Never write a file our own additions broke.
    _parse_toml(new_text, system_config_file)
    system_config_file.write_text(new_text, encoding="utf-8")
    logger.info(
        "Config file updated with missing managed keys: %s",
        system_config_file,
    )


def _load_packaged_defaults() -> tuple[Path, dict[str, Any]]:
    """Read the packaged default config.toml shipped with the CLI."""
    default_config_file = Path(__file__).parent / "config.toml"
    if not default_config_file.exists():
        raise FileNotFoundError(
            f"The default config.toml could not be found at {default_config_file}"
        )
    return default_config_file, _load_toml(default_config_file)


def _load_user_config(default_config_file: Path) -> dict[str, Any]:
    """Sync managed keys, then read the user config (local wins).

    Priority: ``./config.toml`` in the current directory, then the
    system config directory (e.g. ~/AppData/Local/anime-sama_api).
    """
    local_config = Path("config.toml")
    system_config_dir = Path(user_config_dir("anime-sama_api", appauthor=False))
    system_config_file = system_config_dir / "config.toml"

    # Sync managed options before reading the user config
    sync_managed_config(default_config_file, system_config_file)

    if local_config.exists():
        return _load_toml(local_config)
    if system_config_file.exists():
        return _load_toml(system_config_file)

    # Recreate default config if not found anywhere
    system_config_dir.mkdir(parents=True, exist_ok=True)
    copy(default_config_file, system_config_file)
    logger.info("Default config created at %s", system_config_file)
    return {}


def _normalize_languages(raw_languages: Any) -> list[Lang]:
    """Map legacy ``VO`` to ``VOSTFR`` and drop unknown languages."""
    languages: list[Lang] = []
    for lang in raw_languages:
        if lang == "VO":
            lang = "VOSTFR"
        if lang in lang2ids:
            languages.append(lang)
        else:
            logger.warning("'%s' is not a valid language, ignoring it.", lang)
    return languages


def _normalize_download_path(raw_path: Any) -> Path:
    """Expand ``~``; default to the system Downloads/Anime-Sama folder."""
    if not raw_path:
        return Path(user_downloads_dir()) / "Anime-Sama"
    return Path(raw_path).expanduser()


def _normalize_player_command(raw_command: Any) -> list[str]:
    """Normalize ``internal_player_command`` to argv form (list)."""
    if isinstance(raw_command, str):
        return _parse_player_command(raw_command)
    if raw_command is None:
        return []
    if isinstance(raw_command, list) and all(
        isinstance(part, str) for part in raw_command
    ):
        return raw_command
    raise ConfigError(
        "Invalid internal_player_command: expected a string or a list "
        f"of strings, got {type(raw_command).__name__}"
    )


def _extract_players_config(config_dict: dict[str, Any]) -> PlayersConfig:
    """Build PlayersConfig from ``players_hostname``, dropping legacy keys."""
    players_data = config_dict.pop("players_hostname", {})
    config_dict.pop("players", None)  # Old key removal
    return PlayersConfig(**players_data)


def _normalize_episode_path(episode_path: str) -> str:
    """Fix the legacy ``{serie}`` placeholder spelling."""
    return episode_path.replace("{serie}", "{series}")


def load_config() -> Config:
    try:
        return _build_config()
    except ConfigError:
        raise
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        # Any other failure while reading or validating the config
        # files (unreadable file, unknown key, wrong value type...)
        # surfaces as one clean error type for callers to handle.
        raise ConfigError(f"Invalid configuration: {exc}") from exc


def _build_config() -> Config:
    default_config_file, config_dict = _load_packaged_defaults()
    config_dict.update(_load_user_config(default_config_file))

    # Backward compatibility and data cleaning
    config_dict["prefer_languages"] = _normalize_languages(
        config_dict.get("prefer_languages", [])
    )
    config_dict["download_path"] = _normalize_download_path(
        config_dict.get("download_path")
    )
    config_dict["internal_player_command"] = _normalize_player_command(
        config_dict.get("internal_player_command")
    )
    config_dict["players_config"] = _extract_players_config(config_dict)
    config_dict["episode_path"] = _normalize_episode_path(config_dict["episode_path"])
    max_retry_time = config_dict.get("max_retry_time")
    if not isinstance(max_retry_time, int) or isinstance(max_retry_time, bool):
        raise ConfigError(
            "Invalid max_retry_time: expected an integer, got "
            f"{type(max_retry_time).__name__}"
        )

    return Config(**config_dict)


# The exported ``config`` singleton is loaded lazily through the module
# ``__getattr__`` below (PEP 562): importing this module — and therefore
# the package — never reads the disk, so a malformed config.toml only
# raises, with a message naming the file, on first access to ``config``.
_config: Config | None = None

if TYPE_CHECKING:
    config: Config


def _get_config() -> Config:
    global _config
    if _config is None:
        _config = load_config()
    return _config


def __getattr__(name: str) -> Any:
    if name == "config":
        return _get_config()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted([*globals(), "config"])
