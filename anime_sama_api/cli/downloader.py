import asyncio
import logging
import os
import random
import re
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from hashlib import sha1
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast
from urllib.parse import urlparse

from rich import get_console
from rich.console import Group
from rich.live import Live
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    ProgressColumn,
    TaskID,
    TextColumn,
    TimeRemainingColumn,
    TotalFileSizeColumn,
    TransferSpeedColumn,
)
from rich.table import Column
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

if TYPE_CHECKING:
    from yt_dlp import _LoggerProtocol, _Params

from ..episode import (
    DeferredPlayers,
    Episode,
    Languages,
    Players,
    iter_resolved_players,
    resolve_reference,
)
from ..langs import Lang
from ..link_resolver import LinkError, RateLimitedError, validate_url
from ..site_http import redact_urls, safe_url
from ..utils import decoded_traversal
from .config import PlayersConfig
from .error_handling import reaction_to, ydl_log_filter

logger = logging.getLogger(__name__)
logger.addFilter(ydl_log_filter)
console = get_console()


class _DownloadSession:
    """Progress bars owned by one download call.

    Built from an explicit ``show_players`` flag, never from the
    config singleton, and never shared between calls.
    """

    def __init__(self, show_players: bool = False) -> None:
        columns: list[str | ProgressColumn] = [
            "[bold blue]{task.fields[episode_name]}",
            BarColumn(bar_width=None),
            "[progress.percentage]{task.percentage:>3.1f}%",
            TransferSpeedColumn(),
            TotalFileSizeColumn(),
            TimeRemainingColumn(compact=True, elapsed_when_finished=True),
        ]
        if show_players:
            columns.insert(
                1,
                TextColumn(
                    "[green]{task.fields[site]}",
                    table_column=Column(max_width=12),
                    justify="right",
                ),
            )
        self.downloads = Progress(*columns, console=console)
        self.total = Progress(
            TextColumn("[bold cyan]{task.description}"),
            BarColumn(bar_width=None),
            MofNCompleteColumn(),
            TimeRemainingColumn(elapsed_when_finished=True),
            console=console,
        )
        self.group = Group(self.total, self.downloads)


class _DownloadableEpisode(Protocol):
    """The episode surface ``download`` uses (``Episode`` and
    ``LazyEpisode`` both satisfy it, so no cast at the seam)."""

    @property
    def name(self) -> str: ...

    @property
    def series_name(self) -> str: ...

    @property
    def season_name(self) -> str: ...

    @property
    def languages(self) -> Languages: ...

    def consume_player(
        self,
        prefer_languages: list[Lang],
        prefer_players: list[str] | None = None,
        ban_players: list[str] | None = None,
    ) -> Generator[str]: ...


_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "CONIN$",
    "CONOUT$",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}

# Known containers yt-dlp can write as the download itself. Only an
# empty exact output with one of these extensions may be dropped
# before a try, and only a non-empty new/changed file with one of
# these extensions counts as success (allowlist: sidecars and
# non-media output such as .html/.bin/.exe never do); a
# pre-existing untouched file never counts either.
_MEDIA_EXTENSIONS = frozenset(
    {
        ".3g2",
        ".3gp",
        ".aac",
        ".ac3",
        ".aiff",
        ".asf",
        ".avi",
        ".dts",
        ".eac3",
        ".f4v",
        ".flac",
        ".flv",
        ".m2ts",
        ".m2v",
        ".m4a",
        ".m4b",
        ".m4v",
        ".mka",
        ".mkv",
        ".mov",
        ".mp2",
        ".mp3",
        ".mp4",
        ".mpeg",
        ".mpg",
        ".mts",
        ".oga",
        ".ogg",
        ".ogv",
        ".opus",
        ".rm",
        ".rmvb",
        ".ts",
        ".vob",
        ".wav",
        ".webm",
        ".wma",
        ".wmv",
    }
)

# Files kept next to the video (subtitles, description, metadata,
# thumbnail, notes): they never prove a download succeeded and
# are never deleted.
_SIDECAR_EXTENSIONS = frozenset(
    {
        ".ass",
        ".description",
        ".jpeg",
        ".jpg",
        ".json",
        ".nfo",
        ".png",
        ".srt",
        ".ssa",
        ".ttml",
        ".txt",
        ".vtt",
        ".webp",
    }
)

_SUBTITLE_EXTENSIONS = frozenset({".ass", ".srt", ".ssa", ".ttml", ".vtt"})


def _is_exact_output_name(name: str, stem: str) -> bool:
    """Whether *name* is an exact output name for *stem* (both
    case-folded): a name yt-dlp may write for this episode.

    That is ``<stem>.<media|sidecar>``, the ``.part``/``.ytdl``
    temporary names (including ``.part-Frag<N>`` fragments) of such
    an output or on their own, and yt-dlp's infix names
    (``.info.json``, ``.live_chat.json``, a merge ``.temp.<media>``,
    a format intermediate ``.f<id>.<media>`` and a language subtitle
    ``.<lang>.<subtitle>``). An infix neighbour such as
    ``<stem>.sample.mkv`` is a user file, not an exact output.
    """
    if not name.startswith(f"{stem}."):
        return False
    parts = name[len(stem) + 1 :].split(".")
    if parts[-1] in {"part", "ytdl"} or re.fullmatch(r"part-frag\d+", parts[-1]):
        if len(parts) == 1:
            return True
        parts = parts[:-1]
    if len(parts) == 1:
        return f".{parts[0]}" in _MEDIA_EXTENSIONS | _SIDECAR_EXTENSIONS
    if len(parts) != 2:
        return False
    infix, extension = parts[0], f".{parts[1]}"
    return (
        parts in (["info", "json"], ["live_chat", "json"])
        or (infix == "temp" and extension in _MEDIA_EXTENSIONS)
        or (
            re.fullmatch(r"f\d+[a-z0-9-]*", infix) is not None
            and extension in _MEDIA_EXTENSIONS
        )
        or (
            re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]+)*", infix) is not None
            and extension in _SUBTITLE_EXTENSIONS
        )
    )


def sanitize_path_segment(segment: str) -> str:
    """Make one path segment (series, season or episode name) safe to use
    as a file or directory name.

    Site-provided names are untrusted: separators, ``..`` traversals,
    control characters, percent-encoded traversals/separators and
    Windows-reserved device names are neutralized so the produced
    file always stays inside the target directory.
    """
    traversal = decoded_traversal(segment)
    if traversal is not None:
        # Clean the decoded form ("../etc" -> "__etc"); dropping any
        # remaining "%" keeps a too-deeply-encoded name inert.
        segment = traversal.replace("%", "_")
    # Unicode category Cc covers the C0 controls, DEL and the C1
    # controls (U+0080-U+009F).
    cleaned = "".join(
        "_" if char in '/\\<>:"|?*' or unicodedata.category(char) == "Cc" else char
        for char in segment
    )
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    cleaned = cleaned.rstrip(" .").lstrip(" ")
    if cleaned in ("", ".", ".."):
        return "_"
    if cleaned.split(".")[0].rstrip(" ").upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = "_" + cleaned
    if len(cleaned.encode()) > 200:
        # Cap at 200 UTF-8 bytes, stable hash suffix (255 limit).
        stem, dot, ext = cleaned.rpartition(".")
        keep = dot and stem and len(ext.encode()) <= 10 and " " not in ext
        base, extension = (stem, f".{ext}") if keep else (cleaned, "")
        suffix = f"-{sha1(cleaned.encode()).hexdigest()[:8]}{extension}"
        budget = 200 - len(suffix.encode())
        cleaned = base.encode()[:budget].decode(errors="ignore").rstrip(" .") + suffix
    return cleaned


class _DownloadStopped(Exception):
    """Stop requested through the ``stopped`` event during a download.

    Raised by the yt-dlp progress hook so an in-flight download aborts
    at the next progress report instead of running to completion;
    ``download`` catches it and returns False.
    """


def _episode_full_path(
    episode: _DownloadableEpisode, path: Path, episode_path: str, ep_year: int | None
) -> Path:
    """The output path (without extension) for one episode.

    Defence in depth behind the config validation: whatever template
    a caller passes, the resolved final path must stay strictly
    inside ``path`` (the download_path), symlinks included, or
    Percent-encoded traversal/separator template segments are
    refused too. ValueError is raised before yt-dlp sees it. A normal
    template returns exactly the joined path it returned before,
    unresolved.
    """
    error = ValueError(
        f"Invalid episode_path {episode_path!r}: the episode would be "
        f"written outside download_path {str(path)!r}; episode_path "
        "must be a relative path inside download_path"
    )
    if any(
        segment != "." and decoded_traversal(segment) is not None
        for segment in episode_path.replace("\\", "/").split("/")
    ):
        raise error
    full_path = (
        path
        / episode_path.format(
            series=sanitize_path_segment(episode.series_name),
            season=sanitize_path_segment(episode.season_name),
            episode=sanitize_path_segment(episode.name),
            release_year_parentheses="" if ep_year is None else f" ({ep_year})",
        )
    ).expanduser()
    download_path = path.expanduser().resolve()
    resolved = full_path.resolve()
    if resolved == download_path or not resolved.is_relative_to(download_path):
        raise error
    return full_path


def download(
    episode: _DownloadableEpisode,
    path: Path,
    episode_path: str = "{episode}",
    prefer_languages: list[Lang] | None = None,
    players_config: PlayersConfig | None = None,
    concurrent_fragment_downloads: int = 3,
    max_retry_time: int = 1024,
    video_format: str = "",
    format_sort: str = "",
    ep_year: int | None = None,
    *,
    _total_task_id: TaskID | None = None,
    stopped: threading.Event | None = None,
    _suffix: int | None = None,
    _session: _DownloadSession | None = None,
) -> bool:
    """Download one episode with yt-dlp; return True on success.

    Player URLs are tried in preference order until one downloads;
    each attempt retries transient failures with backoff up to
    ``max_retry_time``. Returns False when no player is available
    or every attempt fails, and when an OSError prevents resolving
    the output path or scanning/removing a pre-existing empty
    output (that episode is isolated, never the whole batch). An
    exact output name (media, ``.part``/``.ytdl`` or sidecar) that
    is a symlink also returns False, refused before the attempt:
    the link is never followed or deleted, so a planted dangling
    link cannot redirect the write outside ``path``.
    ``episode_path`` is a format template
    (``{series}``, ``{season}``, ``{episode}``,
    ``{release_year_parentheses}``) joined under ``path``; the
    substituted segments are sanitized and a template whose final
    path would escape ``path`` raises ValueError. When ``stopped``
    is given and gets set (Ctrl+C), the download aborts promptly --
    in-flight via the progress hook, between retries by waking the
    backoff wait -- and returns False.
    """
    session = _session or _DownloadSession()
    if prefer_languages is None:
        prefer_languages = ["VOSTFR"]
    if players_config is None:
        players_config = PlayersConfig([], [])
    if stopped is not None and stopped.is_set():
        if _total_task_id is not None:
            session.total.update(_total_task_id, advance=1)
        return False
    if not any(episode.languages.values()):
        logger.error("No player available")
        if _total_task_id is not None:
            session.total.update(_total_task_id, advance=1)
        return False
    me = session.downloads.add_task(
        "download", episode_name=episode.name, site="", total=None
    )
    task = next(t for t in session.downloads.tasks if t.id == me)
    try:
        try:
            full_path = _episode_full_path(episode, path, episode_path, ep_year)
        except OSError as exception:
            logger.error("Could not download %s: %s", episode.name, exception)
            return False
        if _suffix is not None:
            # Another episode in the batch resolves to the same path:
            # append the suffix multi_download reserved for this
            # episode (its final path is unique within the batch)
            # so each download gets its own file instead of being
            # skipped (overwrites are off).
            full_path = Path(f"{full_path} ({_suffix})")
        # The folder the product must resolve into, captured before
        # any attempt: a later swap of the output folder (or an
        # ancestor) for a symlink elsewhere must not redirect the
        # write or the verdict. ``_episode_full_path`` already
        # refused a stem resolving outside ``path``; re-check the
        # folder itself here so the captured folder is inside it.
        try:
            download_root = path.expanduser().resolve()
            expected_parent = full_path.parent.resolve()
        except OSError as exception:
            logger.error("Could not download %s: %s", episode.name, exception)
            return False
        if expected_parent != download_root and not (
            expected_parent.is_relative_to(download_root)
        ):
            logger.error(
                "Could not download %s: output folder %s resolves "
                "outside download_path %s",
                episode.name,
                full_path.parent,
                path,
            )
            return False

        def output_files() -> dict[Path, tuple[int, int, int, int]]:
            # Only the exact <stem>.<one extension> output name: an
            # infix neighbour (Episode 1.sample.mkv) is a user file,
            # never deleted and never a success, and partial yt-dlp
            # files never count. The (size, mtime_ns, ctime_ns, inode)
            # snapshot lets a session tell what it actually produced
            # or modified, not merely what shares a prefix. A
            # symlink at the exact output name never counts and is
            # never deleted (``is_file``/``stat`` would follow it to
            # its target, possibly outside), and neither does a
            # file resolving outside the expected output folder.
            prefix = f"{full_path.name}.".casefold()
            parent = full_path.parent
            candidates = parent.iterdir() if parent.is_dir() else []
            files: dict[Path, tuple[int, int, int, int]] = {}
            for candidate in candidates:
                name = candidate.name.casefold()
                if not name.startswith(prefix):
                    continue
                extension = name[len(prefix) :]
                if not extension or "." in extension or extension in {"part", "ytdl"}:
                    continue
                if candidate.is_symlink():
                    continue
                if candidate.is_file():
                    if candidate.resolve().parent != expected_parent:
                        continue
                    stat = candidate.stat()
                    files[candidate] = (
                        stat.st_size,
                        stat.st_mtime_ns,
                        stat.st_ctime_ns,
                        stat.st_ino,
                    )
            return files

        def symlinked_output() -> Path | None:
            # The exact output a planted symlink would redirect, or
            # the output folder when it no longer resolves to the
            # expected folder. Checked before every attempt (a
            # previous player/retry may have planted the link):
            # ``lexists`` because a dangling link reports
            # ``exists()`` False, ``is_symlink`` without following
            # the target, so the refusal leaves link and target
            # untouched.
            if full_path.parent.resolve() != expected_parent:
                return full_path.parent
            parent = full_path.parent
            if not parent.is_dir():
                return None
            stem = full_path.name.casefold()
            for candidate in parent.iterdir():
                if (
                    _is_exact_output_name(candidate.name.casefold(), stem)
                    and os.path.lexists(candidate)
                    and candidate.is_symlink()
                ):
                    return candidate
            return None

        def hook(data: object) -> None:
            if stopped is not None and stopped.is_set():
                raise _DownloadStopped
            if not isinstance(data, dict) or data.get("status") != "downloading":
                return
            task.total = data.get("total_bytes") or data.get("total_bytes_estimate")
            session.downloads.start_task(me)
            session.downloads.update(me, completed=data.get("downloaded_bytes", 0))

        option: _Params = {
            "outtmpl": str(full_path).replace("%", "%%") + ".%(ext)s",
            "concurrent_fragment_downloads": concurrent_fragment_downloads,
            "progress_hooks": [hook],
            # yt-dlp accepts a stdlib Logger at runtime; the stub protocol
            # describes yt-dlp's own logger class instead.
            "logger": cast("_LoggerProtocol", logger),
            "format": video_format,
            "format_sort": format_sort.split(","),
            "continuedl": False,
            "overwrites": False,
        }
        # Snapshot once for the whole download session, not per
        # attempt or player: a file written by an attempt that then
        # fails is skipped by yt-dlp on the next try (overwrites
        # off, exit 0, untouched) and must still count as this
        # session's output. Files already present here are
        # pre-existing neighbours: untouched, they never count.
        try:
            before = output_files()
        except OSError as exception:
            logger.error("Could not download %s: %s", episode.name, exception)
            return False
        success = False
        for player in episode.consume_player(
            prefer_languages, players_config.prefers, players_config.bans
        ):
            if stopped is not None and stopped.is_set():
                break
            try:
                validate_url(player)
            except (LinkError, ValueError):
                logger.warning("Skipping invalid player URL %r", safe_url(player))
                continue
            session.downloads.reset(
                me,
                start=False,
                completed=0,
                episode_name=episode.name,
                site=urlparse(player).hostname,
            )
            task.total = None
            retry_time = 1
            success = False
            # Overwrites off: yt-dlp skips existing files yet
            # succeeds, so drop an empty exact known-media output
            # before each try. Sidecars and infix neighbours are
            # user files: never deleted.
            try:
                for candidate, (size, *_snapshot) in output_files().items():
                    if size == 0 and candidate.suffix.casefold() in _MEDIA_EXTENSIONS:
                        logger.warning("Removing empty file %s", candidate)
                        candidate.unlink(missing_ok=True)
            except OSError as exception:
                logger.error("Could not download %s: %s", episode.name, exception)
                continue
            while True:
                # Refuse before the attempt, never write through a
                # symlinked exact output: the path issue is the
                # same for every player, so stop here.
                try:
                    blocked = symlinked_output()
                except OSError as exception:
                    logger.error("Could not download %s: %s", episode.name, exception)
                    return False
                if blocked is not None:
                    logger.error(
                        "Refusing to download %s: %s is a symlink or "
                        "resolves outside the output folder",
                        episode.name,
                        blocked,
                    )
                    return False
                try:
                    with YoutubeDL(option) as ydl:
                        error_code = cast(int, ydl.download([player]))
                        if not error_code:
                            # Success needs a real output from
                            # this session: a non-empty media file
                            # (allowlist above, so sidecars and
                            # non-media output never count) at the
                            # exact output name that is
                            # new or changed since the session
                            # snapshot (an earlier attempt may have
                            # written it before failing). An untouched
                            # pre-existing file, zero output, an
                            # empty video, sidecars alone and infix
                            # neighbours are failures. Re-check the
                            # product itself: it must not be a
                            # symlink and must resolve into the
                            # expected output folder, so a link or
                            # folder planted during the attempt
                            # cannot turn an outside file into a
                            # success.
                            success = any(
                                snapshot[0] > 0
                                and not candidate.is_symlink()
                                and candidate.resolve().parent == expected_parent
                                and candidate.suffix.casefold() in _MEDIA_EXTENSIONS
                                and candidate.suffix.casefold()
                                not in _SIDECAR_EXTENSIONS
                                and before.get(candidate) != snapshot
                                for candidate, snapshot in output_files().items()
                            )
                            if not success:
                                logger.error("No non-empty output for %s", full_path)
                        else:
                            logger.fatal(
                                "The download encountered an error code %s. Please report this to the developer with URL: %s",
                                error_code,
                                safe_url(player),
                            )
                        break
                except _DownloadStopped:
                    return False
                except OSError as exception:
                    logger.error("Could not download %s: %s", episode.name, exception)
                    break
                except DownloadError as exception:
                    match reaction_to(exception.msg):
                        case "continue":
                            break
                        case "retry":
                            if retry_time >= max_retry_time:
                                break
                            logger.warning(
                                "%s interrupted (%s). Retrying in %ss.",
                                episode.name,
                                redact_urls(exception.msg or ""),
                                retry_time,
                            )
                            delay = retry_time * random.uniform(0.8, 1.2)
                            if stopped is not None:
                                # Interruptible backoff: Ctrl+C must not
                                # wait out a sleep of up to ~512 s.
                                if stopped.wait(delay):
                                    return False
                            else:
                                time.sleep(delay)
                            retry_time *= 2
                        case "":
                            logger.fatal(
                                "The above error wasn't handled. Please report it to the developer with URL: %s",
                                safe_url(player),
                            )
                            break
            if success:
                break
        return success
    finally:
        session.downloads.update(me, visible=False)
        if _total_task_id is not None:
            session.total.update(_total_task_id, advance=1)


def multi_download(
    episodes: Sequence[_DownloadableEpisode],
    path: Path,
    episode_path: str = "{episode}",
    concurrent_downloads: dict[str, int] | None = None,
    prefer_languages: list[Lang] | None = None,
    players_config: PlayersConfig | None = None,
    max_retry_time: int = 1024,
    video_format: str = "",
    format_sort: str = "",
    eps_years: Sequence[int | None] | None = None,
    *,
    stopped: threading.Event | None = None,
    _session: _DownloadSession | None = None,
) -> list[bool]:
    """Download several episodes concurrently; return one bool per episode.

    Episodes download in parallel threads (``concurrent_downloads``
    sets the ``video``/``fragment`` worker counts); results keep
    the input order. An empty input returns an empty list. Setting
    ``stopped`` aborts every in-flight download promptly (see
    ``download``). Episodes resolving to the same output path
    (e.g. same name) get a suffix appended, ``name (1)``,
    ``name (2)``, ..., so no download is silently skipped as
    already present. Final paths are reserved in a set before
    downloading: an episode whose path is unique in the batch
    keeps it (even ``name (1)``), and each duplicate takes the
    first suffix, starting from its position in the batch, whose
    final path is still free -- so ``name``, ``name``,
    ``name (1)`` yields three distinct files. An OSError while
    resolving one episode's path (or raised by its download)
    isolates that episode as ``False``: the other episodes still
    run and the partial bilan keeps the input order. A template
    escaping ``path`` (ValueError) still refuses the whole batch
    before anything downloads, as it is a config error. If
    resolving an episode hits ``RateLimitedError``, every
    in-flight download still settles, a partial summary names
    what downloaded and what did not, then the error re-raises
    so the CLI keeps its rate-limit exit code.
    """
    if not episodes:
        return []
    concurrent_downloads = concurrent_downloads or {}
    if prefer_languages is None:
        prefer_languages = ["VOSTFR"]
    if players_config is None:
        players_config = PlayersConfig([], [])
    session = _session or _DownloadSession()
    years = list(eps_years or [])
    years += [None] * max(0, len(episodes) - len(years))
    # Detect output-path collisions before downloading in parallel.
    # Case-folded: the target filesystem may be case-insensitive.
    base_paths: list[Path | None] = []
    for episode, year in zip(episodes, years):
        try:
            base_paths.append(_episode_full_path(episode, path, episode_path, year))
        except OSError as exception:
            logger.error("Could not download %s: %s", episode.name, exception)
            base_paths.append(None)
    keys = [
        "" if base_path is None else str(base_path).casefold()
        for base_path in base_paths
    ]
    counts = Counter(keys)
    # Reserve every final path in a set until it is unique: paths
    # unique in the batch are reserved as-is first, then each
    # duplicate bumps its suffix (from its batch position) past
    # any final path already reserved -- its own suffixed name
    # may be another episode's plain name (A, A, "A (1)").
    reserved = {key for key in keys if key and counts[key] == 1}
    suffixes: list[int | None] = []
    for position, (base_path, key) in enumerate(zip(base_paths, keys), start=1):
        if base_path is None or counts[key] == 1:
            suffixes.append(None)
            continue
        suffix = position
        candidate = f"{base_path} ({suffix})".casefold()
        while candidate in reserved:
            suffix += 1
            candidate = f"{base_path} ({suffix})".casefold()
        reserved.add(candidate)
        suffixes.append(suffix)
    batch = session.total.add_task("Episodes processed", total=len(episodes))
    with (
        Live(session.group, console=console),
        ThreadPoolExecutor(
            max_workers=max(1, concurrent_downloads.get("video", 1))
        ) as executor,
    ):
        futures = [
            None
            if base_path is None
            else executor.submit(
                download,
                episode,
                path,
                episode_path,
                prefer_languages,
                players_config,
                concurrent_downloads.get("fragment", 1),
                max_retry_time,
                video_format,
                format_sort,
                ep_year=year,
                _total_task_id=batch,
                stopped=stopped,
                _suffix=suffix,
                _session=session,
            )
            for episode, year, suffix, base_path in zip(
                episodes, years, suffixes, base_paths
            )
        ]
        # Collect every outcome before raising: a rate limit (or any
        # other failure) must not lose the other episodes' results.
        # An OSError (preflight ``None`` future or raised by the
        # download) only isolates its episode as ``False``.
        results: list[bool] = []
        errors: list[Exception | None] = []
        for episode, future in zip(episodes, futures):
            if future is None:
                session.total.update(batch, advance=1)
                results.append(False)
                errors.append(None)
                continue
            try:
                results.append(future.result())
                errors.append(None)
            except OSError as exception:
                logger.error("Could not download %s: %s", episode.name, exception)
                results.append(False)
                errors.append(None)
            except Exception as exc:  # noqa: BLE001 -- re-raised below
                results.append(False)
                errors.append(exc)
    rate_limited = next(
        (error for error in errors if isinstance(error, RateLimitedError)), None
    )
    if rate_limited is not None:
        downloaded = [episode.name for episode, ok in zip(episodes, results) if ok]
        not_downloaded = [
            episode.name for episode, ok in zip(episodes, results) if not ok
        ]
        console.print(
            f"Rate limit reached: downloads stopped ({rate_limited}). "
            f"Partial summary: {len(downloaded)} of {len(episodes)} "
            f"episode(s) downloaded ({', '.join(downloaded) or 'none'}); "
            f"not downloaded: {', '.join(not_downloaded) or 'none'}.",
            style="red",
            markup=False,
        )
        raise rate_limited
    for error in errors:
        if error is not None:
            raise error
    return results


class LazyEpisode:
    """Episode proxy resolving deferred player links on demand.

    It delegates the ``Episode`` interface used by ``download`` (names,
    languages, ``consume_player``) so downloads can start before every
    link is resolved.
    """

    def __init__(
        self,
        episode: Episode,
        loop: asyncio.AbstractEventLoop,
        resolve: Callable[[Players, str], Awaitable[str]],
        stopped: threading.Event,
    ) -> None:
        self._episode = episode
        self._loop = loop
        self._resolve = resolve
        self._stopped = stopped
        self.streams: list[AsyncGenerator[str, None]] = []

    @property
    def name(self) -> str:
        return self._episode.name

    @property
    def series_name(self) -> str:
        return self._episode.series_name

    @property
    def season_name(self) -> str:
        return self._episode.season_name

    @property
    def languages(self) -> Languages:
        return self._episode.languages

    def consume_player(
        self,
        prefer_languages: list[Lang],
        prefer_players: list[str] | None = None,
        ban_players: list[str] | None = None,
    ) -> Generator[str]:
        # Signature-compatible with Episode.consume_player (keyword
        # included); preferred hostnames rank the resolved URLs of
        # each language (see iter_resolved_players).
        stream = iter_resolved_players(
            self._episode,
            prefer_languages,
            ban_players or (),
            self._resolve,
            prefer_players=prefer_players or (),
        )
        self.streams.append(stream)

        async def next_url():
            if self._stopped.is_set():
                raise StopAsyncIteration
            return await anext(stream)

        while not self._stopped.is_set():
            future = asyncio.run_coroutine_threadsafe(next_url(), self._loop)
            try:
                url = future.result()
            except StopAsyncIteration:
                return
            except RateLimitedError:
                self._stopped.set()
                raise
            if self._stopped.is_set():
                return
            yield url


class DownloadConfig(Protocol):
    """The config attributes ``download_episodes`` relies on (read-only)."""

    @property
    def show_players(self) -> bool: ...

    @property
    def download_path(self) -> Path: ...

    @property
    def episode_path(self) -> str: ...

    @property
    def concurrent_downloads(self) -> dict[str, int]: ...

    @property
    def prefer_languages(self) -> list[Lang]: ...

    @property
    def players_config(self) -> PlayersConfig: ...

    @property
    def max_retry_time(self) -> int: ...

    @property
    def format(self) -> str: ...

    @property
    def format_sort(self) -> str: ...


async def download_episodes(
    episodes: Sequence[Episode], config: DownloadConfig, year: int | None = None
) -> bool:
    episodes = list(episodes)
    if not episodes:
        return True
    loop = asyncio.get_running_loop()
    stopped = threading.Event()
    api_slots = asyncio.Semaphore(3)
    locks: dict[int, asyncio.Lock] = {}

    async def resolve(players: Players, reference: str) -> str:
        async with api_slots:
            if stopped.is_set():
                return ""
            if not isinstance(players, DeferredPlayers):
                return await resolve_reference(players, reference)
            lock = locks.setdefault(id(players.resolver), asyncio.Lock())
            async with lock:
                if stopped.is_set():
                    return ""
                try:
                    return await resolve_reference(players, reference)
                except RateLimitedError:
                    stopped.set()
                    raise

    proxies = [LazyEpisode(ep, loop, resolve, stopped) for ep in episodes]

    def run() -> list[bool]:
        return multi_download(
            proxies,
            config.download_path,
            config.episode_path,
            config.concurrent_downloads,
            config.prefer_languages,
            config.players_config,
            config.max_retry_time,
            config.format,
            config.format_sort,
            [year] * len(proxies),
            stopped=stopped,
            _session=_DownloadSession(config.show_players),
        )

    worker = asyncio.create_task(asyncio.to_thread(run))
    try:
        results = await asyncio.shield(worker)
        return all(results)
    except asyncio.CancelledError:
        stopped.set()
        with suppress(Exception):
            await asyncio.shield(worker)
        raise
    finally:
        for proxy in proxies:
            for stream in proxy.streams:
                await stream.aclose()
