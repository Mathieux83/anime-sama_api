# Config loading in three steps: read the packaged defaults, add any
# missing managed keys to the user config (existing user values are
# never rewritten), then merge user values over the defaults. The
# exported ``config`` singleton is lazy (see bottom).
import logging
import math
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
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
# These constants are the single source of truth for the sync.
MANAGED_TOP_LEVEL_KEYS = ("format", "format_sort")
PLAYERS_SECTION_KEY = "players_hostname"
MANAGED_PLAYERS_KEYS = ("prefers", "bans")
MANAGED_KEYS = frozenset({*MANAGED_TOP_LEVEL_KEYS, PLAYERS_SECTION_KEY})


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


_BARE_KEY = r"[A-Za-z0-9_-]+"
_QUOTED_KEY = r"""(?:"(?:[^"\\]|\\.)*"|'[^']*')"""
_TOML_KEY = rf"(?:{_BARE_KEY}|{_QUOTED_KEY})"
_SECTION_HEADER = re.compile(
    rf"^\s*\[\[?\s*{_TOML_KEY}(?:\s*\.\s*{_TOML_KEY})*\s*\]\]?\s*(?:#.*)?$"
)
_PLAYERS_SECTION_HEADER = re.compile(
    rf"^\s*\[\s*(?:{PLAYERS_SECTION_KEY}|\"{PLAYERS_SECTION_KEY}\"|"
    rf"'{PLAYERS_SECTION_KEY}')\s*\]\s*(?:#.*)?$"
)
_PLAYERS_SECTION = re.compile(rf"(?ms)^\[{PLAYERS_SECTION_KEY}\].*?(?=^\[|\Z)")


def _toml_string(value: str) -> str:
    """Serialize ``value`` as a TOML basic string.

    Non-ASCII characters (including non-BMP ones) are emitted as-is:
    TOML files are UTF-8, and JSON-style surrogate-pair escapes
    are not valid TOML.
    """
    escapes = {
        '"': '\\"',
        "\\": "\\\\",
        "\b": "\\b",
        "\t": "\\t",
        "\n": "\\n",
        "\f": "\\f",
        "\r": "\\r",
    }
    parts = []
    for char in value:
        if char in escapes:
            parts.append(escapes[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            parts.append(f"\\u{ord(char):04X}")
        else:
            parts.append(char)
    return '"' + "".join(parts) + '"'


def _toml_value(value: Any) -> str:
    """Serialize a packaged default as a TOML value.

    Supports strings, booleans, integers, floats and lists thereof;
    anything else raises ``TypeError`` rather than emitting text
    TOML would reject.
    """
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    raise TypeError(f"Cannot serialize {type(value).__name__} as a TOML default value")


def _missing_lines(
    keys: tuple[str, ...],
    present: dict[str, Any],
    defaults: dict[str, Any],
    newline: str,
) -> list[str]:
    """Lines adding each of ``keys`` absent from ``present``."""
    return [
        f"{key} = {_toml_value(defaults[key])}{newline}"
        for key in keys
        if key not in present and key in defaults
    ]


@dataclass
class _TomlScan:
    """Scanner state while walking TOML lines for header detection.

    Tracks multiline basic and literal strings, single-line
    strings, comments and ``[]``/``{}`` nesting across lines, so a
    ``[...]`` line inside a multiline string value or an array
    continuation is never mistaken for a section header. The input
    already parsed as valid TOML, so strings are terminated.
    """

    multiline: str | None = None  # "basic" or "literal"
    single_line: str | None = None
    bracket_depth: int = 0
    brace_depth: int = 0

    @property
    def at_top_level(self) -> bool:
        """True when the next line starts outside strings and nesting."""
        return (
            self.multiline is None and self.bracket_depth == 0 and self.brace_depth == 0
        )

    def scan_line(self, line: str) -> None:
        self.single_line = None
        index = 0
        while index < len(line):
            index = self._step(line, index)

    def _step(self, line: str, index: int) -> int:
        if self.multiline is not None:
            return self._step_multiline(line, index)
        if self.single_line is not None:
            return self._step_single_line(line, index)
        return self._step_plain(line, index)

    def _step_multiline(self, line: str, index: int) -> int:
        if self.multiline == "basic" and line[index] == "\\":
            return index + 2
        quote = '"' if self.multiline == "basic" else "'"
        if line.startswith(quote * 3, index):
            self.multiline = None
            return _closing_run_end(line, index, quote)
        return index + 1

    def _step_single_line(self, line: str, index: int) -> int:
        char = line[index]
        if self.single_line == "basic" and char == "\\":
            return index + 2
        quote = '"' if self.single_line == "basic" else "'"
        if char == quote:
            self.single_line = None
        return index + 1

    def _step_plain(self, line: str, index: int) -> int:
        char = line[index]
        if char == "#":
            return len(line)
        opening = _multiline_opening(line, index)
        if opening is not None:
            self.multiline = opening
            return index + 3
        if char in "\"'":
            self.single_line = "basic" if char == '"' else "literal"
        else:
            self._track_bracket(char)
        return index + 1

    def _track_bracket(self, char: str) -> None:
        if char == "[":
            self.bracket_depth += 1
        elif char == "]":
            self.bracket_depth = max(0, self.bracket_depth - 1)
        elif char == "{":
            self.brace_depth += 1
        elif char == "}":
            self.brace_depth = max(0, self.brace_depth - 1)


def _multiline_opening(line: str, index: int) -> str | None:
    """``"basic"``/``"literal"`` when a multiline string opens here."""
    if line.startswith('"""', index):
        return "basic"
    if line.startswith("'" * 3, index):
        return "literal"
    return None


def _closing_run_end(line: str, index: int, quote: str) -> int:
    """Index just past a multiline closing run of ``quote``.

    A closing run is 3-5 quotes (extra quotes are string content);
    a longer run closes the string after its first 3 quotes.
    """
    run = 0
    while index + run < len(line) and line[index + run] == quote:
        run += 1
    return index + (run if run <= 5 else 3)


def _line_can_be_a_header(lines: list[str]) -> list[bool]:
    """Per line: does it start outside strings, arrays and inline tables?"""
    scan = _TomlScan()
    eligible: list[bool] = []
    for line in lines:
        eligible.append(scan.at_top_level)
        scan.scan_line(line)
    return eligible


def _find_header(
    lines: list[str], eligible: list[bool], pattern: re.Pattern[str]
) -> int | None:
    """Index of the first header line matching ``pattern``, if any."""
    return next(
        (
            index
            for index, line in enumerate(lines)
            if eligible[index] and pattern.match(line.rstrip("\r\n"))
        ),
        None,
    )


def _is_preserved(new_value: Any, user_value: Any) -> bool:
    """True when every user value survives unchanged in ``new_value``.

    Dicts may only gain keys; any other value must be strictly equal
    (same type, same value).
    """
    if isinstance(user_value, dict):
        return isinstance(new_value, dict) and all(
            key in new_value and _is_preserved(new_value[key], value)
            for key, value in user_value.items()
        )
    return type(new_value) is type(user_value) and new_value == user_value


def _additions_verified(
    new_text: str,
    user_data: dict[str, Any],
    top_level_additions: dict[str, Any],
    players_additions: dict[str, Any],
    appended_players: dict[str, Any] | None,
) -> bool:
    """Re-parse ``new_text`` and check the additions landed correctly.

    Every pre-existing user value must be preserved, and each added
    key must be present in the parsed data with its packaged
    default. Any mismatch means the text scan misread the file
    (e.g. a header look-alike inside a string), so the caller must
    not write.
    """
    try:
        new_data = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError:
        return False
    if not _is_preserved(new_data, user_data):
        return False
    top_level_ok = all(
        new_data.get(key) == value for key, value in top_level_additions.items()
    )
    new_players = new_data.get(PLAYERS_SECTION_KEY)
    players_ok = not players_additions or (
        isinstance(new_players, dict)
        and all(
            new_players.get(key) == value for key, value in players_additions.items()
        )
    )
    appended_ok = appended_players is None or (
        isinstance(new_players, dict)
        and all(
            new_players.get(key) == value for key, value in appended_players.items()
        )
    )
    return top_level_ok and players_ok and appended_ok


def _plan_players_additions(
    user_data: dict[str, Any],
    default_players: Any,
    lines: list[str],
    eligible: list[bool],
    newline: str,
) -> tuple[list[str], dict[str, Any], dict[str, Any] | None, int | None]:
    """Plan the ``[players_hostname]`` part of the additive sync.

    Returns ``(lines_to_insert, additions, section_to_append,
    header_index)``: missing sub-keys go under an existing header,
    a wholly missing section is appended, and a section defined
    inline or through dotted keys (no header to insert under)
    plans nothing, leaving the defaults to apply in memory.
    """
    if PLAYERS_SECTION_KEY not in user_data:
        appended = default_players if isinstance(default_players, dict) else None
        return [], {}, appended, None
    user_players = user_data[PLAYERS_SECTION_KEY]
    if not isinstance(user_players, dict) or not isinstance(default_players, dict):
        return [], {}, None, None
    lines_to_insert = _missing_lines(
        MANAGED_PLAYERS_KEYS, user_players, default_players, newline
    )
    if not lines_to_insert:
        return [], {}, None, None
    header = _find_header(lines, eligible, _PLAYERS_SECTION_HEADER)
    if header is None:
        return [], {}, None, None
    additions = {
        key: default_players[key]
        for key in MANAGED_PLAYERS_KEYS
        if key not in user_players and key in default_players
    }
    return lines_to_insert, additions, None, header


def _with_appended_players_section(
    new_text: str, default_text: str, newline: str
) -> str | None:
    """``new_text`` plus the packaged ``[players_hostname]`` section.

    ``None`` when the packaged text has no such section to copy.
    """
    section_match = _PLAYERS_SECTION.search(default_text)
    if section_match is None:
        return None
    section_text = newline.join(section_match.group(0).splitlines())
    if new_text:
        if not new_text.endswith(newline):
            new_text += newline
        new_text += newline
    return new_text + section_text + newline


def _insert_additions(
    lines: list[str],
    eligible: list[bool],
    top_level_lines: list[str],
    players_lines: list[str],
    players_header: int | None,
    newline: str,
) -> str:
    """``lines`` with the planned additions inserted, joined back.

    Players sub-keys go right after their header, top-level keys
    before the first section (or at end of file when there is
    none). The players insertion runs first: its header sits at or
    after the first section, so the top-level index stays valid.
    Only lines actually inserted after gain a missing newline.
    """

    def terminate(index: int) -> None:
        if 0 <= index < len(lines) and not lines[index].endswith(("\n", "\r")):
            lines[index] += newline

    if players_lines and players_header is not None:
        terminate(players_header)
        lines[players_header + 1 : players_header + 1] = players_lines

    if top_level_lines:
        first_section = _find_header(lines, eligible, _SECTION_HEADER)
        insert_at = len(lines) if first_section is None else first_section
        if insert_at == len(lines):
            terminate(insert_at - 1)
        lines[insert_at:insert_at] = top_level_lines

    return "".join(lines)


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
    section is appended at end of file. Header detection ignores
    lines inside multiline strings and arrays, and the result is
    verified by re-parsing: if any user value changed or an added
    key is not where it belongs, ``user_text`` is returned
    unchanged (the defaults then apply in memory only). Existing
    lines keep their exact bytes, CRLF included; inserted lines use
    the file's own line ending. Returns ``user_text`` unchanged
    when nothing is missing, so a complete file is never rewritten,
    not even to add a final newline.
    """
    newline = "\r\n" if "\r\n" in user_text else "\n"
    lines = user_text.splitlines(keepends=True)
    eligible = _line_can_be_a_header(lines)

    top_level_lines = _missing_lines(
        MANAGED_TOP_LEVEL_KEYS, user_data, default_data, newline
    )
    top_level_additions = {
        key: default_data[key]
        for key in MANAGED_TOP_LEVEL_KEYS
        if key not in user_data and key in default_data
    }
    players_lines, players_additions, appended_players, players_header = (
        _plan_players_additions(
            user_data,
            default_data.get(PLAYERS_SECTION_KEY),
            lines,
            eligible,
            newline,
        )
    )

    if not top_level_lines and not players_lines and appended_players is None:
        return user_text

    new_text = _insert_additions(
        lines,
        eligible,
        top_level_lines,
        players_lines,
        players_header,
        newline,
    )

    if appended_players is not None:
        with_section = _with_appended_players_section(new_text, default_text, newline)
        if with_section is None:
            appended_players = None
        else:
            new_text = with_section

    if not _additions_verified(
        new_text,
        user_data,
        top_level_additions,
        players_additions,
        appended_players,
    ):
        logger.warning(
            "Config sync skipped: the missing managed keys could not "
            "be added without altering existing values; defaults "
            "apply in memory only."
        )
        return user_text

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

    # Read and write bytes: text mode would translate CRLF line
    # endings on read, destroying the user's exact line endings.
    default_bytes = default_config_file.read_bytes()
    default_text = default_bytes.decode("utf-8")
    default_data = _parse_toml(default_text, default_config_file)

    # First launch: simply copy the packaged config
    if not system_config_file.exists():
        system_config_file.parent.mkdir(parents=True, exist_ok=True)
        system_config_file.write_bytes(default_bytes)
        logger.info("Default config created at %s", system_config_file)
        return

    try:
        user_text = system_config_file.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"Invalid config file {system_config_file}: {exc}") from exc
    user_data = _parse_toml(user_text, system_config_file)

    new_text = _add_missing_managed_keys(
        user_text, user_data, default_text, default_data
    )
    if new_text == user_text:
        return

    # Never write a file our own additions broke.
    _parse_toml(new_text, system_config_file)
    system_config_file.write_bytes(new_text.encode("utf-8"))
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


def _system_config_file() -> Path:
    """Path of the system config.toml (e.g. ~/AppData/Local/...)."""
    return Path(user_config_dir("anime-sama_api", appauthor=False)) / "config.toml"


def _load_user_config(default_config_file: Path) -> dict[str, Any]:
    """Read the effective user config without writing anything.

    Priority: ``./config.toml`` in the current directory, then the
    system config directory. The system file is parsed even when a
    local file wins, so a syntactically invalid system file is
    reported instead of silently ignored. Persisting missing
    managed keys is ``sync_managed_config``'s job, called by
    ``_build_config`` only after the effective config validates,
    so a config that fails to load is never written to.
    """
    system_config_file = _system_config_file()
    system_data: dict[str, Any] | None = None
    if system_config_file.exists():
        system_data = _load_toml(system_config_file)

    local_config = Path("config.toml")
    if local_config.exists():
        return _load_toml(local_config)
    if system_data is not None:
        return system_data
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

    # Validate value types before any normalization: a wrongly typed
    # value (``download = "false"`` is truthy, ``video = "5"``) must
    # fail here with the field named, not misbehave or crash later.
    # ``bool`` is an ``int`` subclass, so integers reject it explicitly.
    def invalid(name: str, expected: str, value: Any) -> ConfigError:
        return ConfigError(
            f"Invalid {name}: expected {expected}, got {type(value).__name__}"
        )

    def check_string(name: str) -> None:
        if not isinstance(config_dict.get(name), str):
            raise invalid(name, "a string", config_dict.get(name))

    def check_boolean(name: str) -> None:
        if not isinstance(config_dict.get(name), bool):
            raise invalid(name, "a boolean", config_dict.get(name))

    def check_integer(name: str, value: Any) -> None:
        if not isinstance(value, int) or isinstance(value, bool):
            raise invalid(name, "an integer", value)

    def check_string_list(name: str, value: Any) -> None:
        if not isinstance(value, list):
            raise invalid(name, "a list of strings", value)
        for item in value:
            if not isinstance(item, str):
                raise ConfigError(
                    f"Invalid {name}: expected a list of strings, "
                    f"got a list containing {type(item).__name__}"
                )

    check_string_list("prefer_languages", config_dict.get("prefer_languages", []))
    download_path = config_dict.get("download_path")
    if download_path is not None and not isinstance(download_path, str):
        raise invalid("download_path", "a string", download_path)
    for name in ("episode_path", "format", "format_sort", "url", "provider_url"):
        check_string(name)
    for name in ("download", "show_players"):
        check_boolean(name)
    check_integer("max_retry_time", config_dict.get("max_retry_time"))

    concurrent_downloads = config_dict.get("concurrent_downloads")
    if not isinstance(concurrent_downloads, dict):
        raise invalid(
            "concurrent_downloads", "a table of integers", concurrent_downloads
        )
    for key, value in concurrent_downloads.items():
        check_integer(f"concurrent_downloads.{key}", value)

    players_hostname = config_dict.get("players_hostname", {})
    if not isinstance(players_hostname, dict):
        raise invalid("players_hostname", "a table", players_hostname)
    for key, value in players_hostname.items():
        if key not in MANAGED_PLAYERS_KEYS:
            raise ConfigError(
                f"Invalid players_hostname.{key}: unknown key, "
                f"expected only {', '.join(MANAGED_PLAYERS_KEYS)}"
            )
        check_string_list(f"players_hostname.{key}", value)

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
    episode_path = _normalize_episode_path(config_dict["episode_path"])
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
    config_dict["episode_path"] = episode_path

    config = Config(**config_dict)

    # The effective config is valid: now persist any missing managed
    # keys (or create the default file on first launch). Validating
    # first means a config that fails to load is never written to.
    sync_managed_config(default_config_file, _system_config_file())
    return config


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
