# User config is deliberately minimal (audit point 11 v2): the file
# only holds the six settings a user actually tunes, plus
# ``config_version``. Everything else (retry, yt-dlp format, site
# URLs, concurrency, player hostname ranking) lives in memory as the
# constants below and never reaches the user file, so there is no
# packaged config.toml to drift out of sync.
#
# On the first launch after an update, a legacy file (no
# ``config_version``, or an older one) is migrated once: the old file
# is backed up next to it (``config.toml.bak-<date>``), the six kept
# values are carried over untouched and the rest is dropped. A
# current file is never rewritten. An unreadable file is backed up
# and replaced by a clean default, with a warning -- never guessed
# at. The exported ``config`` singleton is lazy (see bottom).
import json
import logging
import re
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from string import Formatter
from typing import TYPE_CHECKING, Any

# import platformdirs for config_dir and download_dir
from platformdirs import user_config_dir, user_downloads_dir

from ..langs import Lang, lang2ids
from ..utils import _atomic_write_bytes, _decoded_traversal

logger = logging.getLogger(__name__)

CONFIG_VERSION = 1

# Read cap (audit tour 4 point 14): a real config is a few
# hundred bytes; past 1 MiB the file is unreadable (backed up
# streamed, reset to default, warning) instead of being read
# whole into memory.
_MAX_CONFIG_BYTES = 1024 * 1024

# The only keys written to the user file, with their defaults.
_USER_DEFAULTS: dict[str, Any] = {
    "prefer_languages": ["VOSTFR"],
    "download_path": "~/Downloads/Anime-Sama",
    "episode_path": "{series}/{season}/{episode}",
    "download": True,
    "show_players": False,
    "internal_player_command": "mpv",
}

# Built-in settings: not user-configurable, never in the file.
_MAX_RETRY_TIME = 1024
_FORMAT = "bestvideo*+bestaudio/best"
_FORMAT_SORT = "res"
_URL = ""
_PROVIDER_URL = "https://anime-sama.pw/"
_CONCURRENT_DOWNLOADS = {"fragment": 3, "video": 5}
_PLAYERS_PREFERS = [
    "ansembed.net",
    "uqload.vc",
    "jamespatterncamera.com",
    "sendvid.com",
    "sibnet.ru",
]
_PLAYERS_BANS: list[str] = []


class ConfigError(ValueError):
    """A config file exists but cannot be used; the message names it."""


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


def _system_config_file() -> Path:
    """Path of the system config.toml (e.g. ~/AppData/Local/...)."""
    return Path(user_config_dir("anime-sama_api", appauthor=False)) / "config.toml"


def _default_user_values() -> dict[str, Any]:
    return {
        key: list(value) if isinstance(value, list) else value
        for key, value in _USER_DEFAULTS.items()
    }


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    # JSON string escaping is valid TOML basic-string escaping,
    # except DEL (U+007F): JSON leaves it literal, TOML forbids it
    # unescaped, and a migrated file holding one would read back as
    # unreadable and get backed up and reset, losing the settings.
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007F")


def _render_user_config(values: dict[str, Any]) -> str:
    """The minimal user file: version + the six kept settings."""
    lines = [
        "# anime-sama_api configuration.",
        "# Only these settings are configurable; everything else uses",
        "# built-in defaults. Delete this file to reset it.",
        "",
        f"config_version = {CONFIG_VERSION}",
        "",
        "# Languages at the start of the list are preferred over the",
        "# ones that come after. Possible values:",
        '# "VASTFR", "VCN", "VF", "VJSTFR", "VKR", "VQC", "VOSTFR"',
        f"prefer_languages = {_toml_value(values['prefer_languages'])}",
        "",
        "# Where to put the downloads",
        f"download_path = {_toml_value(values['download_path'])}",
        "# How to organize the downloads (you can use {series}",
        "# {season} {episode} {release_year_parentheses})",
        f"episode_path = {_toml_value(values['episode_path'])}",
        "",
        "# If it downloads or plays the selected episodes",
        f"download = {_toml_value(values['download'])}",
        f"show_players = {_toml_value(values['show_players'])}",
        "",
        "# What application to use to play",
        f"internal_player_command = {_toml_value(values['internal_player_command'])}",
        "",
    ]
    return "\n".join(lines)


def _backup_config_file(path: Path) -> Path:
    """Copy ``path`` to a dated ``.bak`` sibling; return the backup."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    counter = 0
    while True:
        suffix = f"-{counter}" if counter else ""
        backup = path.with_name(f"{path.name}.bak-{stamp}{suffix}")
        counter += 1
        # Never write through a symlink: a dangling one reports
        # exists() False and exclusive creation follows it on Windows.
        if backup.is_symlink():
            continue
        try:
            # "xb": a same-second backup is never overwritten.
            # Streamed in chunks: backing up an oversize file
            # must not read it whole either (point 14).
            with path.open("rb") as source, backup.open("xb") as handle:
                while chunk := source.read(64 * 1024):
                    handle.write(chunk)
        except FileExistsError:
            continue
        return backup


def _write_user_config(path: Path, values: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _render_user_config(values).encode("utf-8")
    _atomic_write_bytes(path, data)


def _validate_user_values(values: dict[str, Any]) -> None:
    """Type-check the six kept values, naming the offending field.

    A wrongly typed value (``download = "false"`` is truthy) must
    fail here, not misbehave or crash later.
    """

    def invalid(name: str, expected: str, value: Any) -> ConfigError:
        return ConfigError(
            f"Invalid {name}: expected {expected}, got {type(value).__name__}"
        )

    def check_string_list(name: str, value: Any) -> None:
        if not isinstance(value, list):
            raise invalid(name, "a list of strings", value)
        for item in value:
            if not isinstance(item, str):
                raise ConfigError(
                    f"Invalid {name}: expected a list of strings, "
                    f"got a list containing {type(item).__name__}"
                )

    check_string_list("prefer_languages", values["prefer_languages"])
    for name in ("download_path", "episode_path"):
        if not isinstance(values[name], str):
            raise invalid(name, "a string", values[name])
    for name in ("download", "show_players"):
        if not isinstance(values[name], bool):
            raise invalid(name, "a boolean", values[name])
    command = values["internal_player_command"]
    if not isinstance(command, str):
        check_string_list("internal_player_command", command)


def _extract_user_values(parsed: dict[str, Any]) -> dict[str, Any]:
    """The six kept keys from a parsed file, defaults for missing."""
    values = _default_user_values()
    unknown = sorted(set(parsed) - values.keys() - {"config_version"})
    if unknown:
        logger.warning(
            "Unknown config key(s) %s: ignoring them; known keys are %s.",
            ", ".join(unknown),
            ", ".join(sorted(values)),
        )
    for key in values:
        if key in parsed:
            values[key] = parsed[key]
    return values


def _load_user_config() -> dict[str, Any]:
    """Read the user config from the system config directory only.

    A ``./config.toml`` in the current directory is deliberately not
    read: it could set ``internal_player_command`` and get an
    arbitrary program launched just by running the CLI from a folder
    someone else prepared.

    Absent file: a clean minimal default is written. Legacy file
    (``config_version`` missing or older): backed up, then rewritten
    minimal with the six kept values preserved. Current file: read
    as-is, never rewritten. Unreadable file: backed up, replaced by
    a clean default, warning logged. A readable file whose kept
    values have wrong types raises ``ConfigError`` and is left
    strictly untouched -- no guessing, no silent reset.
    """
    system_file = _system_config_file()
    if not system_file.exists():
        values = _default_user_values()
        _write_user_config(system_file, values)
        logger.info("Default config created at %s", system_file)
        return values

    try:
        with system_file.open("rb") as handle:
            raw = handle.read(_MAX_CONFIG_BYTES + 1)
        if len(raw) > _MAX_CONFIG_BYTES:
            raise ValueError(f"larger than {_MAX_CONFIG_BYTES} bytes")
        parsed = tomllib.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        # ValueError covers UnicodeDecodeError and
        # tomllib.TOMLDecodeError, plus the oversize raise above.
        # RecursionError: tomllib recurses on deeply nested arrays;
        # that is an unreadable file, not a crash through the CLI.
        backup = _backup_config_file(system_file)
        values = _default_user_values()
        _write_user_config(system_file, values)
        logger.warning(
            "Config file %s is unreadable (%s); it was backed up to %s "
            "and replaced by a clean default config.",
            system_file,
            exc,
            backup,
        )
        return values

    version = parsed.get("config_version")
    values = _extract_user_values(parsed)
    _validate_user_values(values)

    if isinstance(version, int) and not isinstance(version, bool):
        if version == CONFIG_VERSION:
            return values
        if version > CONFIG_VERSION:
            logger.warning(
                "Config file %s has config_version %s, newer than this "
                "version of anime-sama_api supports (%s); reading the "
                "known settings and leaving the file untouched.",
                system_file,
                version,
                CONFIG_VERSION,
            )
            return values

    backup = _backup_config_file(system_file)
    _write_user_config(system_file, values)
    logger.info(
        "Config file %s migrated to config_version %s: your settings "
        "were kept, the previous file was backed up to %s, and "
        "settings that are no longer configurable now use built-in "
        "defaults.",
        system_file,
        CONFIG_VERSION,
        backup,
    )
    return values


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
    if not languages:
        raise ConfigError(
            "Invalid prefer_languages: no valid language in "
            f"{list(raw_languages)!r}; list at least one known language"
        )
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


def _normalize_episode_path(episode_path: str) -> str:
    """Fix the legacy ``{serie}`` placeholder spelling."""
    return episode_path.replace("{serie}", "{series}")


def _validate_episode_path(episode_path: str) -> None:
    """Reject a template that could write outside ``download_path``.

    The template is joined under ``download_path``, so it must stay
    relative: no ``..`` segment (either separator, on every platform),
    no rooted, drive, UNC or ``~`` prefix, and not empty or ``.``
    (which would name ``download_path`` itself). The downloader
    re-checks the resolved final path, so this is the clear early
    error, not the only barrier.
    """
    try:
        fields = list(Formatter().parse(episode_path))
    except ValueError as exc:
        raise ConfigError(f"Invalid episode_path {episode_path!r}: {exc}") from exc
    # Attribute/index access ({series.__class__}, {series[0]}) resolves
    # against the substituted string in str.format, so a plain field
    # name is the only accepted form, like conversion/format spec.
    if any(
        spec or conversion or (field and ("." in field or "[" in field))
        for _, field, spec, conversion in fields
    ):
        raise ConfigError(
            f"Invalid episode_path {episode_path!r}: placeholders must be "
            "plain names, without attribute or index access, conversion "
            "('!r') or format spec (':...')"
        )
    segments = re.split(r"[/\\]", episode_path)
    if (
        not any(segment not in ("", ".") for segment in segments)
        or any(
            segment != "." and _decoded_traversal(segment) is not None
            for segment in segments
        )
        or episode_path.startswith(("/", "\\"))
        or re.match(r"[A-Za-z]:", episode_path)
        or re.match(r"~[^/\\]*(?:[/\\]|$)", episode_path)
    ):
        raise ConfigError(
            f"Invalid episode_path {episode_path!r}: it must be a relative "
            "path inside download_path, without '..' or percent-encoded "
            "traversal segments or an absolute (rooted, drive, UNC or "
            "'~') prefix"
        )


def load_config() -> Config:
    try:
        return _build_config()
    except ConfigError:
        raise
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        # Any other failure while reading or validating the config
        # file surfaces as one clean error type for callers to handle.
        raise ConfigError(f"Invalid configuration: {exc}") from exc


def _build_config() -> Config:
    values = _load_user_config()

    episode_path = _normalize_episode_path(values["episode_path"])
    _validate_episode_path(episode_path)
    # Try the template once with the values the downloader passes, so
    # an unknown placeholder ({ep}) fails at load, not mid-download.
    try:
        episode_path.format(
            series="series",
            season="season",
            episode="episode",
            release_year_parentheses=" (2000)",
        )
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise ConfigError(
            f"Invalid episode_path {episode_path!r}: {exc}; available "
            "placeholders are {series}, {season}, {episode} and "
            "{release_year_parentheses}"
        ) from exc

    return Config(
        prefer_languages=_normalize_languages(values["prefer_languages"]),
        download_path=_normalize_download_path(values["download_path"]),
        episode_path=episode_path,
        download=values["download"],
        show_players=values["show_players"],
        max_retry_time=_MAX_RETRY_TIME,
        format=_FORMAT,
        format_sort=_FORMAT_SORT,
        internal_player_command=_normalize_player_command(
            values["internal_player_command"]
        ),
        url=_URL,
        provider_url=_PROVIDER_URL,
        players_config=PlayersConfig(
            prefers=list(_PLAYERS_PREFERS), bans=list(_PLAYERS_BANS)
        ),
        concurrent_downloads=dict(_CONCURRENT_DOWNLOADS),
    )


# The exported ``config`` singleton is loaded lazily through the module
# ``__getattr__`` below (PEP 562): importing this module -- and therefore
# the package -- never reads the disk, so a malformed config.toml only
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
