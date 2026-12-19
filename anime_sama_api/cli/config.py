# Config loading in three steps: read the packaged defaults, sync the
# managed keys into the user config, then merge user values over the
# defaults. The exported ``config`` singleton is lazy (see bottom).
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


def sync_managed_config(
    default_config_file: Path,
    system_config_file: Path,
) -> None:
    """Sync only the managed technical options between two config files.

    Copies the managed keys from the installed package's config.toml
    into the user's config.toml (AppData / system config), preserving
    comments, blank lines, and user preferences.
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

    # Check whether a managed technical option changed
    changed = any(user_data.get(key) != default_data.get(key) for key in MANAGED_KEYS)

    if not changed:
        return

    # 1. Update format and format_sort
    for key in ("format", "format_sort"):
        pattern = re.compile(rf"(?m)^(\s*{key}\s*=\s*).*$")

        replacement = rf'\1"{default_data[key]}"'

        if pattern.search(user_text):
            user_text = pattern.sub(replacement, user_text, count=1)
        else:
            user_text += f'\n{key} = "{default_data[key]}"\n'

    # 2. Update the [players_hostname] section
    section_pattern = re.compile(r"(?ms)^\[players_hostname\].*?(?=^\[|\Z)")

    default_section_match = re.search(
        r"(?ms)^\[players_hostname\].*?(?=^\[|\Z)",
        default_text,
    )

    if default_section_match:
        user_text = section_pattern.sub(
            default_section_match.group(0),
            user_text,
            count=1,
        )

    system_config_file.write_text(user_text, encoding="utf-8")

    logger.info(
        "Config file Up-to-Date : %s",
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
