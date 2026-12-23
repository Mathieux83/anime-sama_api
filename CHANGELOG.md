# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Changed

- The user `config.toml` is now minimal (audit point 11): it only
  contains `config_version`, `prefer_languages`, `download_path`,
  `episode_path`, `download`, `show_players` and
  `internal_player_command`. Every other setting lives in the
  packaged defaults and is applied in memory only, instead of being
  written to (and kept in sync in) your file. On the first launch
  after updating, an existing configuration file is migrated once
  to this format: your values for the settings above are preserved,
  and the original file is saved first as a dated `.bak` backup. A
  configuration file that is already up to date is never rewritten.
  If the file is corrupted (for example, invalid TOML), it is saved
  as a dated `.bak` backup, the default values are used, and a
  warning is printed. A minimal default file is still created on
  first launch.
- **Breaking:** the CLI no longer reads a `./config.toml` in the
  current directory; only the system config directory is read. A
  local file could set `internal_player_command` and get an
  arbitrary program launched just by running the CLI from a folder
  someone else prepared. Move any settings kept in `./config.toml`
  to the system config file.
- Search fetches later result pages with bounded concurrency
  (5 at a time) instead of firing every page at once, which
  invited HTTP 429s; the CLI also refuses an empty anime name
  instead of requesting the whole catalogue.
- Dead code removed: the `langs.py` `__main__` live-site probe,
  the unused `zip_varlen` helper, and the link resolver's
  `min_interval` throttle (hardcoded to 0, never configurable).
- Season language pages are fetched with bounded concurrency
  (5 at a time) instead of sequentially, in `LangId` order; a
  fatal failure, or cancelling the call, cancels and drains the
  sibling fetches instead of leaving them running detached
  (rescan point 10).
- Dead code removed: the unused `normalize`, `is_error_handle`
  and `play_file` helpers, and the stale `TODO.md` and `Tree.md`
  (rescan point 11).
- Lockfile updated: httpx 0.29.0, platformdirs 4.16.0,
  yt-dlp 2026.12.12, ruff 0.17.8, mypy 2.5.0, pytest 9.2.0 and
  pytest-asyncio 1.5.0 (plus transitive updates). `ty` stays at
  0.0.90 pending a separate decision; `pyproject.toml` floors are
  unchanged.

### Fixed

- Search reads the result page count from the pagination block
  only, capped at 500 pages with a warning: a stray `page=`
  elsewhere in the page (script, card, footer) no longer sizes
  the fetch fan-out (rescan point 1).
- Download final paths are reserved before the batch starts, so
  a suffixed duplicate can no longer collide with another
  episode's plain name: `name`, `name`, `name (1)` now yields
  three distinct files instead of a silently skipped download
  (rescan point 2).
- CLI selections escape Rich markup in site names, so brackets
  in a name are shown literally instead of being interpreted as
  styling (rescan point 3).
- An unknown language ID is dropped when `Languages` is built,
  with a warning naming the ID, instead of crashing episode
  access later with a `KeyError` (rescan point 4).
- `Catalogue` and `Season` validate their page URL at
  construction: anything that is not an absolute http(s) URL
  with a host and a non-empty page path, without query or
  fragment, raises a clear `ValueError` instead of a bare
  `IndexError` or the host being used as the page name. A
  missing trailing slash is added, and names come from the path
  segments (rescan point 5).
- Only an exact `vidmoly.to` hostname is rewritten to
  `vidmoly.net`: the same text in a path, query or longer
  hostname is left untouched, and userinfo and port are
  preserved (rescan point 6).
- The `episode_path` template can no longer escape
  `download_path`: configuration loading rejects `..` segments
  and absolute templates (rooted, drive, UNC or `~`) with a
  clear `ConfigError`, and the downloader raises `ValueError`
  if a resolved final path would still escape, so callers
  bypassing the configuration cannot write outside it
  (rescan point 7).
- Only a missing `rich` or `yt_dlp` (the `[cli]` extra not
  installed) installs the missing-extra stubs; any other import
  failure now surfaces as-is instead of being masked as a
  missing extra (rescan point 8).
- Concurrent first resolves share one page load under a lock,
  instead of racing duplicate page requests whose cache clear
  could wipe a cache the first resolution just filled
  (rescan point 9).
- `AnimeSama` guarantees a trailing slash on `site_url`, so a
  site URL passed without one no longer builds a malformed
  search URL such as `https://example.testcatalogue/`
  (rescan point 12).
- `[players_hostname] prefers` is now honoured when downloading
  and playing: preferred hostnames rank the resolved URLs of each
  language instead of being accepted and ignored.
- CLI selections are bounded: out-of-range picks, empty ranges
  and reversed ranges re-prompt instead of being accepted, and
  range selections come back in ascending order.
- The external player's stdout goes to `DEVNULL` like its stderr
  on Linux/macOS, instead of an unread pipe that could deadlock
  the player once its buffer filled.
- A homepage that mentions maintenance (banner or news) is
  accepted when catalogue links are present, instead of being
  rejected as a maintenance page.
- Ctrl+C stops downloads promptly: the stop signal now reaches
  the in-flight yt-dlp download (aborted at the next progress
  report) and wakes the retry backoff instead of sleeping
  through it for up to ~512 s.
- Config value types are validated at load: a wrongly typed
  value (`download = "false"`, `video = "5"`, an unknown
  `[players_hostname]` key, an `episode_path` with an unknown
  placeholder) now fails immediately with a `ConfigError` naming
  the field, instead of misbehaving or crashing later. Existing
  user values are preserved; see the one-time migration above.
- Percent signs in episode names are escaped in the yt-dlp
  output template, so a name like `100%` no longer corrupts the
  output path.
- Episodes resolving to the same output path (for example two
  episodes with the same name) get their position in the batch
  appended (`name (1)`, `name (2)`, ...) instead of the later
  download being silently skipped as already present while
  counted as a success.
- The legacy catalogue regex fallback is removed: card parsing
  is the live markup, and a page without cards now returns no
  catalogue instead of matching stale markup.
- `{release_year_parentheses}` now renders `Naruto (2002)`; URL-derived
  names are percent-decoded (`mon anime`, not `mon%20anime`).

## [0.4.2.1] - 2026-12-20

### Added

- `EpisodeDataUnavailableError` (a subclass of `RuntimeError`) is
  exported from `anime_sama_api` (`__all__`), so callers can catch
  the episode-data failure case precisely instead of importing it
  from the internal `anime_sama_api.season` module.

### Fixed

- The CLI config sync no longer rewrites user values: customized
  `format`, `format_sort`, and `[players_hostname]` settings in the
  user `config.toml` were forced back to the packaged defaults on
  load, and anything written inside the `[players_hostname]`
  section (for example a `download_path` added at the end of the
  file) was deleted. The sync is now strictly additive — it only
  adds managed keys that are missing, with their packaged
  defaults, and leaves every existing line untouched. A key placed
  inside the wrong table is now reported as a configuration error
  naming the key instead of being silently removed.

## [0.4.2.0] - 2026-12-19

### Added

- CLI play mode: with `download = false`, the selected episodes are
  now played sequentially in the configured external player
  (`internal_player_command`, `mpv` by default) instead of the CLI
  returning silently. An episode with no resolved URL or a failing
  player is reported by name and playback continues with the next
  one, ending with a summary.
- `anime-sama --help` and `anime-sama --version` (argparse; an
  unknown argument prints usage and exits with code 2).
- `GLOSSARY.md` documenting the project vocabulary (provider,
  transfer page, site URL, last valid URL cache, seam, deferred
  players, live test, definitive vs transient failure).
- Site GETs now retry HTTP 408 and 429 responses, honoring the
  `Retry-After` header (seconds or HTTP date, capped at 30 s). An
  exhausted 408/429 returns the response so callers keep their
  semantics; `Season` surfaces a persistent 429 as `RateLimitedError`
  naming the `Retry-After` value.
- `anime_sama_api/py.typed` is shipped in the wheel, so type checkers
  use the package's annotations.
- Internally created HTTP clients send a
  `User-Agent: anime-sama-cli-api/<version>` header with an explicit
  timeout, and their owners (`AnimeSama`, `Catalogue`, `Season`)
  expose `aclose()` and async context-manager support. The CLI's own
  client carries the same header and is closed by the CLI. Injected
  clients are never closed by the library.
- `CliExtraMissingError` (a subclass of `ImportError`) is exported
  from `anime_sama_api` (`__all__`), so callers can catch the
  missing-`[cli]`-extra case precisely instead of relying on
  process exit.

### Changed

- **Breaking (player errors):** internal-player failures now raise
  `PlayerLaunchError`, naming the configured command (an empty
  `internal_player_command` included), instead of calling
  `sys.exit(404)`. The CLI catches it, prints the error, and exits
  with code 1; library code embedding the player must handle the
  exception instead of relying on process exit.
- **Breaking (empty selection):** `print_selection` no longer takes
  an `exit` parameter and no longer terminates the process on an
  empty choice list; it raises `EmptySelectionError` ("No result.").
  The CLI catches it, prints the message, and exits with code 1
  (previously `sys.exit(404)`). Library code embedding the CLI
  selection helpers must handle the exception.
- **Breaking (missing `[cli]` extra):** without the `cli` extra,
  `download` and `multi_download` now raise `CliExtraMissingError`
  naming the install command, instead of printing the hint and
  calling `sys.exit(1)`. `anime_sama_api.main()` still prints the
  hint and returns exit code 1 in that situation.
- **Breaking (sync deferred players):**
  `DeferredPlayers.sort_and_filter` no longer raises `RuntimeError`.
  It resolves the `lien:` references synchronously (see Fixed) and
  returns the sorted, filtered URLs; code that caught the
  `RuntimeError` to detect deferred players should be removed.
- Season language pages and `LinkResolver` page/API calls now go
  through the shared site-GET seam: transport retries are limited to
  `httpx.TransportError`, and `timeout=None` means "use the client's
  timeout".
- `rich` and `yt-dlp` moved to the `cli` extra
  (`pip install 'anime-sama-cli-api[cli]'`); the base install imports
  and runs the API without them. Unused dependencies `httpx2` and
  `tomli-w` were removed, and `pygments` was updated to 2.20.0.
- The CLI config is loaded lazily on first access instead of at import
  time: importing the package no longer reads the disk, and a malformed
  `config.toml` raises a clear error naming the file when the config is
  first used.
- `Catalogue` hashing now matches its equality (URL only), and
  `Season` is hashable by URL, so both behave correctly in sets and as
  dict keys.
- `Catalogue.chapter_count()` emits a `DeprecationWarning` (Anime-Sama
  no longer provides chapter counts).
- The codebase is fully type-checked (`mypy` and `ty` report no
  diagnostics) and formatted with `ruff format`.
- The `SiteRequestError` exception contract is documented in its
  docstring: catalogue, search, and homepage failures raise
  `SiteRequestError`, which remains catchable as `httpx.HTTPError`.
- Renamed `Players.swapPlayers` to `swap_players`; the old name is
  kept as a compatibility alias, so existing calls keep working.
  The same applies to `utils.is_Literal` → `is_literal` and
  `error_handling.YDL_log_filter` → `ydl_log_filter`.

### Removed

- The unused `PlayMenu` stub and the `EpisodesManager` helper were
  removed from `anime_sama_api.cli.play_menu`; play-mode sequencing
  is internal to `play_menu.async_main`. Code importing either name
  must drop the import.
- Stub methods that only raised `NotImplementedError` were removed:
  `Catalogue.broadcasting_date()` (Anime-Sama exposes no reliable
  broadcast date; use `Catalogue.year()`), `EpisodeRelease.get_real_episodes()`,
  and `AnimeSama.planning()`, `AnimeSama.new_content()`,
  `AnimeSama.classics()` and `AnimeSama.highlights()`. Code calling
  any of them must drop the call; `AnimeSama.new_episodes()` and
  `AnimeSama.search()` are unchanged.

### Fixed

- Live tests no longer hard-code an Anime-Sama domain: they resolve
  the current site once per session through `find_site_url` and build
  their expected catalogue/season URLs from it, so a domain migration
  no longer rots them. The live download test now downloads a real
  short episode (Gumball, `video_format="worst"`) instead of a baked-in
  player URL. Live tests are part of the default local run
  (`uv run pytest tests`); under CI (the `CI` environment variable is
  present) they are deselected automatically so CI stays deterministic
  and offline, and an explicit `-m` expression is always honoured.
- The synchronous API now works on episodes backed by deferred
  players: `Episode.best()` and `Episode.consume_player()` resolve
  the `lien:` references synchronously (network I/O), through a
  worker-thread bridge when an event loop is already running in the
  calling thread. The bridge resolves through a fresh HTTP client,
  closed in its own loop, so the caller's client is never reused
  across event loops (a transport or headers injected into that
  client are not carried over). Failed resolutions are skipped with
  a warning and rate limiting propagates, mirroring
  `aconsume_player()`, which is unchanged and remains the
  recommended path in asynchronous code.
- Download paths are sanitized: series, season and episode names from
  the site can no longer escape the target directory through `/`, `\`,
  `..`, control characters (including the C1 controls
  U+0080–U+009F) or Windows-reserved device names.
- `Catalogue.page()` no longer stays broken after a transient site
  failure: transport errors, 5xx responses after retries, 408, 429,
  and residual 3xx responses are not remembered, so a later call
  re-issues a GET and recovers once the site is back. Only definitive
  failures (4xx other than 408/429) are remembered.
- Catalogue, search, and homepage fetches now follow redirects, so a
  domain migration mid-session no longer breaks them with the default
  client. A residual 3xx response is an error (its body is never
  treated as a page), and the error names the redirect target when
  present and suggests re-resolving the site URL with `find_site_url`.
  An exhausted redirect loop fails immediately with the same honest
  message instead of being retried.
- Error messages for definitive failures (for example 404) no longer
  suggest trying again later, since retrying cannot fix them.
- Unknown or malformed episode-name formats on a season page (an
  unrecognized `resetListe` call, `newSP()`/`newSPF()` without
  arguments, unparseable argument literals) now raise
  `EpisodeDataUnavailableError` naming the format and the page URL,
  instead of `NotImplementedError` or a raw `SyntaxError`/`ValueError`
  crash. The CLI reports it as a clean error with exit code 1.
- A string `internal_player_command` is parsed correctly for Windows
  paths containing spaces (`C:\Program Files\mpv.exe` stays one
  program, with or without following arguments), and quoted argument
  values such as `--title="a b"` stay a single token. The TOML list
  form is unchanged.
- Configuration errors are reported cleanly by the CLI (English
  message, exit code 1) instead of a traceback: a malformed
  `config.toml`, an `internal_player_command` with an unbalanced
  quote, an unknown config key, or an unreadable config file all
  surface as `ConfigError`.
- Episode-name formats carrying invalid argument types no longer
  crash the CLI with a traceback: a non-string `newSPF` argument
  (for example `newSPF(3)`), a `newSP` argument that is neither a
  non-blank string nor a non-negative integer (`bool` excluded, so
  `newSP(3.0)` and `newSP(True)` are rejected too), and fractional,
  boolean, negative, or reversed `creerListe`/`finirListe` bounds
  now raise `EpisodeDataUnavailableError` naming the format and
  the page URL.
  Oversized `creerListe` ranges are capped at the season's episode
  count instead of allocating an unbounded name list, and error
  messages name the correct page URL even when the season URL has
  no trailing slash.


## [0.4.1.4] - 2026-12-19

### Added

- Resilient site GETs: transient failures (timeouts, 5xx) are retried
  with backoff and then reported as `SiteRequestError` with a clear
  message.
- `find_site_url` falls back to a cached last valid site URL (revalidated
  before use) when the provider chain cannot be resolved.
- Live tests are marked `live` and excluded from the default test run.

### Changed

- **Breaking (exceptions):** catalogue, search, and homepage failures
  now raise `SiteRequestError` (a subclass of `httpx.HTTPError`).
  Previously, search and homepage raised `httpx.HTTPStatusError` and
  catalogue page fetches silently returned an empty page on error.
  Code catching `httpx.HTTPError` keeps working; code catching
  `httpx.HTTPStatusError` specifically must switch to
  `SiteRequestError` or `httpx.HTTPError`.

### Fixed

- `new_episodes()` parses the current `as-carte` homepage markup again.
- README configuration paths corrected.
