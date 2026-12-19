# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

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

### Changed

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

### Fixed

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
