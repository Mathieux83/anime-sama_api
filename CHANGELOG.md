# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.4.2.2] - 2026-12-23

### Added

- `ConfigError` is now exported from the package root
  (`from anime_sama_api import ConfigError`), like the other public
  error types, so programmatic users can catch an unusable
  configuration without importing CLI internals. It is a `ValueError`
  subclass and importing it does not require the `[cli]` extra
  (revue 2 point 5).
- `EpisodeRelease`, `LinkError` and `RateLimitedError` are now
  exported from the package root (`from anime_sama_api import ...`),
  like the other public names: `new_episodes()` returns the first
  and player resolution raises the other two (tour 2 vague 3
  point 17).
- `Episode.aconsume_player()` now accepts `prefer_players=[...]`,
  at parity with the synchronous `consume_player()`: preferred
  hostnames rank first within each language. It is keyword-only so
  the existing positional `ban_players` argument keeps its meaning
  (tour 2 vague 3 point 17). Assumed contract: with
  `prefer_players` set, every candidate of a language is resolved
  before any of its URLs is yielded (language order still wins over
  hostname preference), so that language is no longer streamed
  lazily.

### Changed

- Internal refactor, no public behaviour change:
  `link_resolver.py` (1,454 lines) was split by job —
  season-page parsing moved to `page_data.py` and JS-HTML view
  handling to `js_views.py` — leaving `link_resolver.py`
  (337 lines) with network resolution, its errors and
  `validate_url`. Private compatibility re-exports were
  dropped; the public API is unchanged.
- Player resolution now reads the season page's `epsMeta`
  declaration (link id -> host, plus a deleted-video state):
  banned hosts and deleted videos are dropped before any
  `lien.php` request, and preferred hosts are ranked from the
  declaration so resolution stays lazy in preferred order (the
  first URL costs one resolution, with fallback to the next
  candidate). Absent or unreadable metadata keeps the previous
  resolve-everything behaviour, and a lying declaration can only
  degrade the ranking: resolved URLs still pass the usual
  validation and ban check.
- `prefer_players`/`ban_players` now also match player names and
  alias hosts from the page's `lecteursInfos` declaration, in
  addition to exact hostnames: `prefer_players=["vidmoly"]`
  ranks ansembed.net first, `ban_players=["VOE"]` drops every VOE
  alias domain, and naming one alias host (e.g. `voe.sx`) matches
  the whole name. Name matching is case-insensitive and ignores
  surrounding/repeated whitespace. Hosts the page marks dead
  (`mort`) are dropped before any `lien.php` request.

- Season loading no longer probes all nine language ids: one page
  is fetched first (the language named by the season URL,
  otherwise vostfr), its `languesDispo` declaration is read from
  the page's inline scripts without executing JavaScript, and only
  the declared languages are fetched (2 GETs instead of 9 on a
  vostfr+vf season). A missing or unreadable declaration, or a
  first page answering 404/410, falls back to the previous full
  probe; the declaration is bounded in size and filtered to the
  known language ids (optimisation site réel, étape 1).
- Vidmoly player URLs are now normalized to `vidmoly.biz` instead of
  `vidmoly.net`, for both exact `vidmoly.to` and `vidmoly.net`
  hostnames (direct and deferred players alike), mirroring the
  site's own rewrite. Live check on 23 Dec 2026 (3 real embeds):
  `vidmoly.net` only answers a 301 redirect to `vidmoly.biz`, which
  serves the full player directly (HTTP 200). Naming `vidmoly.to`,
  `vidmoly.net` or `vidmoly.biz` in `ban_players`/`prefer_players`
  still bans/prefers the same player.
- Test suite reorganised by topic: the 91 generically named audit
  test files (rescan/revue/tour/vague) are merged into 11 thematic
  files (redaction, URL safety, HTTP redirects and bodies, catalogue
  and season lifecycle, HTML/JS parsing, parsing bounds, download
  safety, players and languages, search and catalogue, CLI/config
  examples, public API surface). No test was added, removed or
  changed: 1603 tests before and after.
- Internal helpers shared between package modules no longer carry
  a leading underscore (`safe_url`, `redact_urls`, `page_js_views`,
  `validated_page_url`, `bounded_int`, `decoded_traversal`,
  `atomic_write_bytes`, `bounded_field`, `host_key`,
  `is_http_downgrade`, `safe_netloc`, `RedirectRefusedError`): the
  underscore now means private to its own module, and the
  package-internal interface is documented in `GLOSSARY.md`.
  These names were never public API (not exported from the package
  root); no behaviour changes (audit tour 4, point 16).
- The user `config.toml` is now minimal (audit point 11): only
  `config_version`, `prefer_languages`, `download_path`,
  `episode_path`, `download`, `show_players` and
  `internal_player_command` remain. Former keys (`max_retry_time`,
  `format`, `format_sort`, `url`, `provider_url`,
  `[concurrent_downloads]`, `[players_hostname]`) are dropped and
  replaced by built-in constants applied in memory only; there is
  no packaged defaults file. A legacy file is migrated once on
  first launch after updating (kept values preserved, original
  saved as a dated `.bak` backup); an up-to-date file is never
  rewritten, a corrupted one is backed up and replaced by a clean
  minimal default with a warning, and a minimal default is created
  on first launch.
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
- Concurrent catalogue search streams with bounded memory (tour 3
  vague 2 point 7): later pages are fetched through a sliding
  window of at most 5 pages in flight or buffered and yielded in
  page order as soon as their turn comes, instead of gathering
  every response (up to 500 pages) before the first result.
  Failed later pages are still skipped, unexpected errors still
  propagate in page order, and closing or cancelling the consumer
  cancels the in-flight window.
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
- **Breaking:** `Catalogue.fancy_name` (and therefore
  `str(catalogue)`) is now plain text: the embedded Rich markup
  (`[bright_black]...`) is gone. Callers that rendered it as Rich
  markup must apply their own styling (and escape the name) instead
  of relying on the markup being present (vague 2 point 11).
- **Breaking:** `get_with_retries` in `anime_sama_api.site_http`
  now takes `follow_redirects: bool | None = None`, where `None`
  (the default) keeps the HTTP client's own redirect policy. The
  previous `httpx.USE_CLIENT_DEFAULT` sentinel (a private httpx
  type) is no longer part of the signature: pass `None`, `True` or
  `False` (vague 3 point 17).
- `Season.episodes()` and `Season.get_all_pages()` cache their
  page/episode fetches: repeat and concurrent calls share one
  batch of GETs under a lock instead of refetching, and the new
  keyword-only `refresh=True` explicitly invalidates the cache and
  refetches. Failures are never cached, and a failed refresh drops
  the stale cache. `Catalogue.page()` fetches are likewise locked
  so concurrent callers share a single GET (vague 2 point 7).
- `Catalogue.page()` and `Catalogue.seasons()` accept
  `refresh=True`, at parity with `Season.episodes(refresh=...)`
  (tour 3 vague 2 point 13): a refresh refetches and replaces
  the cached page or the remembered definitive failure (a
  failed refresh drops the stale cache), while plain calls keep
  serving the cache without a GET.
- Configuration loading is no longer silent about mistakes:
  unknown keys in `config.toml` produce a warning naming them, an
  empty `prefer_languages` list is rejected, and `episode_path`
  placeholders carrying a format spec are rejected with a
  `ConfigError` instead of being accepted and misbehaving later
  (vague 2 point 12).
- CI and release: the test matrix now includes macOS alongside
  Ubuntu and Windows, a lowest-direct job proves the declared
  dependency floors on Python 3.11, and publishing to PyPI is
  gated on the quality job (ruff, mypy, ty, coverage). The
  coverage floor is 85 %, declared once as `fail_under` in
  `pyproject.toml`; the release workflow no longer overrides it
  with a lower `--cov-fail-under` value (vague 3 points 17, 20).
- Downloads run with a per-call download session instead of shared
  module-level state, so concurrent or repeated download calls no
  longer leak state into each other (vague 3 point 18).

### Fixed

- Season pages parse again for long seasons: the anti-abuse caps
  in `parse_page` had the page structure backwards. Each `epsN`
  array is a player holding one reference per episode, so its
  length is the episode count (366 for Bleach saison 1); the
  former 64-reference cap rejected every season over 64
  episodes with `Too many player references`. The caps are now
  64 players and 10,000 episodes per player, still bounding a
  hostile page far above the real structure.
- Python 3.11/3.12 compatibility restored: `array.clear()`
  (Python 3.13+) in the HTML script scanner is replaced by
  `del spans[:]`, and `array[int]` annotations (subscriptable at
  runtime only from Python 3.12) are postponed with
  `from __future__ import annotations`, so the declared
  `requires-python >= 3.11` holds again (CI was red on every
  3.11/3.12 job).
- A fake `var eps1 = [...]` after a line-start `-->` no longer
  overwrites the real episode array (revue 5 point 3): `-->` is a
  JavaScript single-line comment (Annex B HTML-like comment) when
  only whitespace or comments precede it on the line, the exact
  counterpart of the `<!--` opener; the bdd tokenizer now blanks
  it to end of line in both views. A `-->` inside a string,
  template literal or regex, in an episode URL, or
  mid-expression (`a --> b`, decrement then greater-than) is
  preserved.
- Fake `panneauAnime`/`resetListe` calls in inert or foreign
  content no longer count as JavaScript (revue 5 point 4):
  scripts inside `<template>` (nested templates included) or
  `<noscript>` were read as executable, a self-closing
  `<svg><script/></svg>` or `<math><script/></math>` swallowed
  the real script after it, and double-escaped script data
  (`<!--<script>...</script>` followed by the real call on the
  next line) lost that call. A non-self-closing SVG script
  still counts; a MathML script does not.
- `Season` identity no longer moves with adoption, and page
  origins are canonical (revue 5 point 5): `Season.__eq__`/
  `__hash__` followed the mutable `url`, so a season already in a
  set/dict changed hash when adoption moved it (pure origin
  change, or a path change two languages agreed on) -- the
  corruption `Catalogue` fixed in tour 5 vague 2 point 7.
  Identity is now the immutable construction URL, mirroring
  `Catalogue`. Adoption and identity also compared the raw
  netloc, so host case, a trailing DNS root dot or an explicit
  default port counted as an origin change, twins spelled
  `EXAMPLE.test.` / `example.test` were not equal, and language
  votes for `new.test.` / `new.test` disagreed and adopted
  nothing. Page URLs now canonicalise their origin once in
  `validated_page_url` (`canonical_host` plus the effective
  port): equivalent spellings are one URL, a non-default port
  and the scheme still distinguish origins, invalid hosts stay
  rejected, and another series/path is still never adopted
  outside the existing contracts.
- Card origins and public URLs now share one canonical host
  (tour 5 vague 3 point 9): a same-origin card spelled with the
  DNS root dot (`example.test.`) was skipped as cross-origin
  because `_origin_key` compared the raw hostname while
  `host_key` normalised it, and manifestly invalid hosts (`...`,
  `_`, percent-encoded, alternative IPv4 forms like `127.1` or
  `0x7f000001`) passed the shared public-URL validation. Hosts
  are canonicalised once (lowercase, one trailing root dot
  dropped, UTS46 non-transitional IDNA labels -- ``ß.de`` is
  ``xn--zca.de``, never ``ss.de`` (revue 5 point 1) --, canonical
  dotted-quad IPv4 only, compressed IPv6 without zone IDs) and
  invalid hosts are rejected for site, page, player and image
  URLs alike;
  legitimate hosts, subdomains and ports are unchanged.
  (Page-URL identity and adoption still compared the raw netloc
  at that point; revue 5 point 5, above, closed that.)
- URL redaction in logs and messages now also covers forms
  without `//` (tour 5 vague 3 point 10):
  `https:host/path?token=...`, `https:/host/...` and
  `www.host/path?token=...` kept their userinfo, query and
  fragment; they are now stripped like the `//` form,
  preserving the written shape, the path, trailing sentence
  punctuation and ordinary text.
- URL redaction now also covers a `www` host preceded by `.`
  or `-` (revue 5 point 2): `a.www.host/path?token=...`,
  `see.www.host/...` and `-www.host/...` kept their userinfo,
  query and fragment; they are stripped like a bare `www.host`,
  preserving the written prefix, host, path, trailing punctuation
  and ordinary text (`xwww.host` stays untouched).
- A final 5xx response after retries now keeps its HTTP status
  on the raised `SiteRequestError.status_code` (tour 5 vague 3
  point 11) instead of `None`, which stays reserved for
  transport failures with no response; the `is_redirect_status`
  docstring now states its exact 300-399 contract.
- A truncated or trailing-bytes gzip/deflate response body is no
  longer accepted as a whole page (tour 5 vague 2 point 2): the
  bounded decoder never checked the stream end, so a cut body was
  returned as-is and a second gzip member (or any trailing bytes)
  was silently dropped -- and re-fed to the ended decompressor,
  looping forever, when the last piece filled the read bound.
  Chained gzip members now decode as one body, truncated bodies
  and trailing bytes raise `SiteRequestError`, and a
  `Content-Encoding` header naming more than five layers is
  refused instead of recursing once per layer into a
  `RecursionError`. The 10 MiB decoded-body cap and its bounded
  decompression memory are unchanged.
- Fake `panneauAnime`/`resetListe` calls outside a real
  `<script>` element no longer count as JavaScript (tour 5
  vague 2 point 3): calls inside `<script-foo>`-style custom
  elements, `<textarea>`/`<style>`/`<title>` raw text or
  another tag's attribute value were read as script content,
  and an unterminated comment in such a fake could mask the
  real calls after it. Symmetrically, `</script foo>` now
  closes a script as in HTML tokenization, so page text after
  it is no longer read as JavaScript. Real scripts, including
  inside custom elements, are unchanged.
- An HTML-like JS comment in the bdd script no longer lets a fake
  episode array win (tour 5 vague 2 point 4): `<!--` is a
  JavaScript single-line comment (it runs to the end of the line,
  without waiting for a closing `-->`), but the tokenizer only
  knew `//` and `/* */`, so `<!-- var eps1 = [...]` after the real
  declaration stayed live code and overwrote it. `<!--` is now
  blanked to end of line like `//`; a `<!--` inside a string,
  template literal, regex or episode URL stays data and does not
  blank the rest of the line.
- Synchronous `Episode.consume_player()` now ranks
  `prefer_players` across every site language ID serving a
  language (`vf`/`vf1`/`vf2` for VF), like the async
  `aconsume_player()`: a preferred host found only under
  `vf2` now outranks a non-preferred host under `vf`
  instead of each LangId being ranked separately. Without
  `prefer_players`, URLs still stream one player list at a
  time (tour 5 vague 2 point 5).
- A deferred player resolving to `vidmoly.to` is now normalized
  to `vidmoly.net` (tour 5 vague 2 point 6), like a direct
  player: the rewrite only ran in `Players` construction, so a
  `lien:` reference resolved to the exact `vidmoly.to` hostname
  bypassed it on the synchronous and asynchronous consumption
  paths alike (and a `vidmoly.net` ban/prefer never matched it).
  Normalization now happens at the resolution boundary, exact
  hostname only (subdomains, longer hostnames and path/query
  mentions untouched; case and a trailing root dot still count),
  before deduplication and ban/prefer; naming either
  `vidmoly.to` or `vidmoly.net` in `ban_players`/`prefer_players`
  now bans/prefers that player.
- A catalogue redirect can no longer turn the catalogue into another
  series or corrupt sets/dicts holding it (tour 5 vague 2 point 7):
  any valid final URL used to be adopted, including a different
  catalogue path, while `__eq__`/`__hash__` followed the mutable
  `url`, so a catalogue already in a set changed hash mid-flight
  (lookup lost, duplicates admitted) and kept the old name/metadata
  over the new series' seasons. Adoption now follows the season
  prudence with a single vote: only a pure origin change (scheme/host
  moved, catalogue path identical) -- the legitimate domain
  migration -- moves `url`/`site_url`; a different catalogue path is
  never adopted (the page is still used as fetched, seasons resolve
  under the requested catalogue). Identity is immutable:
  `__eq__`/`__hash__` use the construction URL, so even a legitimate
  migration keeps set/dict membership coherent and a twin built at
  the original URL stays equal.
- `LinkResolver` no longer adopts a redirect target verbatim
  (tour 5 vague 2 point 8): a final page URL carrying userinfo
  (`user:password@host`) or a query/fragment token was stored as
  `page_url` and then leaked into the lien.php API request, as
  userinfo in the API URL and as the full Referer header. The
  adopted URL is now validated and stripped of
  userinfo/query/fragment (origin and page path kept), an unusable
  final URL fails the load without touching the previous page
  state, and the API call sanitizes its base/Referer the same way
  even for a resolver built with a dirty page URL.
- A symlinked download output is no longer followed (tour 5
  vague 1 point 1): a dangling symlink at the exact media,
  `.part`/`.ytdl` or sidecar output name inside `download_path`
  pointing outside it was invisible to the snapshot, so yt-dlp
  writing through it created the outside file and the download
  reported success (a link to an existing outside file was
  truncated the same way). The download now refuses before the
  attempt, leaving the link and its target untouched, and a
  product that is a symlink or resolves outside the expected
  output folder never counts as success. Normal downloads are
  unchanged.
- A deeply nested site-URL cache is now ignored instead of
  crashing (revue 4 point 1): `json.loads` raised
  `RecursionError` on a ~800 KiB nested array, which escaped
  the cache reader. The catalogue card cap now counts seen
  cards, not only kept ones, so 600 invalid cards no longer
  each log a warning: invalid cards warn once per page and
  the excess past 500 seen cards is truncated with the
  existing single warning.
- Season URL adoption no longer commits before parsing (revue 4
  point 2): two languages redirected to another series whose pages
  had no usable bdd data raised `EpisodeDataUnavailableError` yet
  the other series URL was already adopted, breaking the "a failed
  batch adopts nothing" contract. Adoption now runs only after
  parsing and only usable (successfully parsed) pages vote, so an
  unusable redirected page cannot move the season or complete
  another language's concordance; legitimate adoption from usable
  pages (pure origin change, concordant path change) is unchanged.
- A `ban_players` entry written with a trailing DNS root dot
  (`b.test.`) is now honored on every path (revue 4 point 5):
  entries and URL hostnames were compared raw (lowercased only),
  so `b.test.` never matched `https://b.test/...` -- sync, async
  streaming and async with `prefer_players` alike, and a trailing
  dot on the URL host bypassed a plain ban. Configured hosts and
  URL hosts are now both normalized through `host_key` (case,
  trailing root dot, IDNA); `prefer_players` entries get the same
  normalization.
- A download writing only an audio container yt-dlp plausibly
  produces no longer reports failure (revue 4 point 5): `.m4b`,
  `.oga`, `.ac3`, `.eac3`, `.dts`, `.aiff` and `.mp2` were missing
  from the media allowlist, so a non-empty output with one of
  those extensions counted as no output. Sidecars stay excluded.
- README caching corrected (tour 4 vague 3 point 15):
  `Catalogue.seasons()` does not cache its result: it reparses the
  cached catalogue page on every call and returns new `Season`
  objects, so a season's episode cache does not carry over between
  `seasons()` calls. Only the page HTML is cached, and
  `refresh=True` drops and refetches it.
- Local config/cache reads are now bounded (tour 4 vague 3
  point 14): a 20 MiB `config.toml` or `last_site_url.json`
  used to be read whole (38-57 MiB peak). Both reads stop at
  1 MiB; past that the config follows the existing unreadable
  contract (full streamed `.bak` backup, clean default,
  warning) and the site-URL cache is ignored. Normal files
  are unchanged.
- Parsing collections are now capped (tour 4 vague 2 point 13): a
  trapped page inside the 10 MiB body cap could build 40 000
  catalogue cards, 40 000 `panneauAnime` season calls or 80 000
  `newSPF` episode names. Cards truncate at 500 per page (16 type
  badges per card) and seasons at 500 per catalogue, each with one
  warning and the excess not constructed, like the existing
  500-page pagination cap. Episode names stop at player rows + 1
  so the name/player mismatch stays detectable; excess
  `newSP`/`newSPF` calls are counted and warned with the counted
  total instead of being constructed or validated.
- `LinkResolver` no longer stampedes the link API or commits a
  half-loaded page (tour 4 vague 2 point 12): concurrent resolves
  of the same lien share one single-flight API call per
  (token, identifier) -- ten concurrent resolves now make one
  call, distinct identifiers stay parallel, and cancelling one
  waiter does not cancel the shared resolution. `load()` parses
  the page before committing anything, so a failed parse leaves
  `page_url`, the parsed data and the cache describing the same
  old page instead of pairing a new URL with the old token/cache.
  Assumed contract: waiters share the leader's outcome, failure
  included; a resolve issued after that failure retries normally.
- Cancelling playback (Ctrl+C) no longer orphans the external
  player (tour 4 vague 2 point 11): the player is terminated,
  killed after a 5 s grace delay if it ignores termination, and
  waited for before the cancellation propagates; a second Ctrl+C
  during cleanup does not abandon it.
- Fake markers in quoted `<script>` attributes no longer create
  phantom seasons or episode names (tour 4 vague 2 point 10): the
  whole-page script scanner ended the opening tag at the first
  `>`, even inside a quoted attribute value, so
  `data-x='>panneauAnime("Fake", ...)'` was read as JavaScript and
  the real markers after the tag were swallowed by the dangling
  quote. The opening-tag scan is now quote-aware for single- and
  double-quoted attribute values (an apostrophe in an unquoted
  value opens nothing), preserving real `panneauAnime` /
  `resetListe` markers.
- Merging episode names across languages is now linear (tour 4
  vague 2 point 9): `Season._extend_episodes` rescanned and
  re-sliced the remaining episodes for every new name, so 8 000
  unmatched names took ~2.25 s despite the 10 000-name cap. It now
  indexes the remaining positions per name, preserving order and
  duplicate consumption exactly.
- JS page views no longer amplify memory ~35x (tour 4 vague 2
  point 8): the comment-free/masked views were built from two
  `list(source)` copies of 1-char strings, nested inside two more
  page-sized lists for whole pages -- a 1 MiB page peaked at
  35.1 MiB, extrapolating to ~335 MiB at the 10 MiB body cap.
  Blanking is now recorded as merged spans in flat `array("I")`
  pairs and each view rebuilt in 64 KiB chunks: the same page
  peaks at 3.0 MiB, and 1 MiB of tiny strings (one span per
  statement) at 5.0 MiB. Offsets, lengths, newline positions and
  fake-marker masking (`epsN`/`epsJeton`/`panneauAnime` in strings,
  comments, templates or page text) are unchanged.
- A download no longer reports success when yt-dlp writes only a
  non-media file (tour 4 vague 2 point 7): an `.html` error page,
  a `.bin`/`.exe` blob or a `.txt` sidecar at the output name used
  to count, because success only excluded known sidecars. Success
  now requires a non-empty new/changed file whose extension is in
  the media allowlist (extended with `.f4v` and other known
  containers: `.3g2`, `.asf`, `.m2v`, `.mka`, `.mts`, `.rm`,
  `.rmvb`, `.vob`, `.wma`), and sidecars stay excluded.
- `ban_players` entries are now normalized (stripped and
  lowercased) on the async streaming path too (tour 4 vague 2
  point 6): `aconsume_player()` without `prefer_players`
  compared the raw entries against the lowercased URL hostname,
  so a ban like ` B.TEST ` was silently ignored there while
  the sync path and the async path with `prefer_players`
  honored it. Bans are normalized once in
  `iter_resolved_players`, matching `_sort_and_filter`.
- Season language batch no longer follows a lone redirect into
  another series (tour 4 vague 1 point 5): every language page is
  fetched from the season URL frozen at batch start, so one
  language redirected to another series/season cannot steer the
  languages still queued behind the concurrency limit, whatever
  the completion timing. Adoption candidates are collected and
  decided once, after the batch: a pure origin change (identical
  parent path) is adopted, a path change only when at least two
  usable languages agree on the same candidate, conflicting
  candidates adopt nothing, and a failed batch adopts nothing
  (only usable pages vote; see revue 4 point 2 above). Assumed
  contract: the redirected language's own page is still used for
  that language (its players resolve against its final URL); only
  the season URL adoption is refused.
- The 10 MiB response-body cap now bounds decompression memory
  (tour 4 vague 1 point 4): gzip/deflate bodies are decoded in
  64 KiB pieces and the cap is checked before a piece is kept, so
  a 50 MiB gzip body is refused peaking near the cap (10.3 MiB
  measured) instead of expanding whole in memory first (116 MiB
  peak measured before). Normal bodies, including raw deflate and
  stacked encodings, are unchanged.
- Deeply nested JSON no longer escapes as `RecursionError`
  (tour 4 vague 1 point 3): a trapped `epsN` array or link-API
  payload with tens of thousands of nested brackets now raises
  `LinkError`, like other malformed JSON, so `Season` isolates
  the trapped language instead of failing the whole season.
- Trapped pages no longer stall catalogue/season/site parsing
  (tour 4 vague 1 point 2): the meta refresh, news,
  correspondence, `clean_html` and VOSTFR flag regexes were
  quadratic to cubic on unclosed/repeated markup (seconds on
  tens of KiB) and are now bounded linear scanners / the
  existing `HTMLParser` pass, with the same captures on
  legitimate markup. One visible correction: a meta refresh
  URL carrying an entity-encoded `&` is no longer truncated
  at its semicolon.
- `LinkResolver.load()` no longer follows an https->http downgrade
  (tour 4 vague 1 point 1): redirects are followed hop by hop
  through `get_without_downgrade`, so a downgrade to a host already
  reached over https -- including one laundered through another
  host -- is refused before any cleartext (http) request is made,
  instead of being adopted as `page_url` and sending the
  `lien.php` token over http. A cross-host http target is still
  allowed and adopted as a new origin.
- Display/example polish (tour 3 vague 3 point 14): `fancy_name`
  no longer ends with a space when only VOSTFR is present
  (episode and new-episode release), catalogue flags follow the
  `Lang` declaration order instead of set order, the RSS example
  emits a single trailing slash on the channel link and derives
  the enclosure type from the image extension (omitted when
  unknown, with no fabricated `length`), and the coverage
  comment in `pyproject.toml` drops its dated percentage (the
  85 floor is unchanged).
- Transport error details no longer leak URL userinfo (tour 3
  vague 2 point 9): the detail now goes through the full URL
  redaction (userinfo, query and fragment stripped) instead of
  a query-only regex that kept `https://user:pass@host/...`
  passwords. Assumed contract: path segments stay visible, so
  a token carried in a signed URL path is not hidden — it
  cannot be told apart from the diagnostic player path that
  error messages exist to show.
- Season episode names no longer truncate silently (tour 3 vague 2
  point 6): a `resetListe` block contributing no name while player
  rows exist now isolates that language with a warning, like an
  unreadable names block, and raises `EpisodeDataUnavailableError`
  when no language contributes, instead of returning no episodes.
  A name/player count mismatch warns naming both counts and pairs
  only up to the shorter list, without inventing episode names for
  extra rows or player-less episodes for extra names.
- Host/origin normalisation (tour 3 vague 2 point 12):
  `prefer_players`/`ban_players` hostnames are stripped and
  lowercased before matching, so `B.TEST` bans `b.test`; catalogue
  and new-episode cards are compared to the site on scheme,
  hostname and effective port, so an explicit default port
  (`:443`/`:80`) is same-origin while a non-default port stays
  cross-origin; and root-relative card URLs keep a `site_url`
  path prefix (`https://example.test/prefix/` +
  `/catalogue/...`), with absolute card URLs unchanged.
- Episode/player counts in a season page are capped (tour 3
  vague 2 point 8): `parse_page` refuses more than 10 000 distinct
  episodes or more than 64 player references per episode with a
  clear `LinkError`, counted on the masked view before the array
  list is built where possible, instead of extrapolating a trapped
  page inside the body cap to hundreds of MB of rows and a
  quadratic season merge. Exactly at each cap stays accepted.
  Assumed contract: the episode cap counts distinct `epsN` keys,
  so redeclaring an existing episode at the cap keeps the
  last-wins behaviour.
- Local writes no longer follow planted symlinks (tour 3 vague 2
  point 10): the user config and the `last_site_url.json` cache
  are written through a uniquely named temporary file created
  exclusively (`xb`, refusing a planted symlink like the config
  backup) and moved into place with `os.replace`, instead of a
  fixed `config.toml.tmp` name / a direct cache write that a
  symlink could redirect onto another file. A config nested
  thousands of levels deep (`prefer_languages = [[[...]]]`) now
  follows the unreadable-file contract -- backup, clean default,
  warning -- instead of raising `RecursionError` through the CLI.
- Catalogue page lifecycle (tour 3 vague 2 point 13): closing
  the owning `AnimeSama` no longer makes a search-issued
  catalogue raise httpx's raw `RuntimeError`: a fetch that needs
  the closed shared client raises the typed `SiteRequestError`
  instead, and the ownership rule is documented (docstrings and
  README). An already cached catalogue page is still served
  without a request.
- Redirect semantics are coherent (tour 3 vague 2 point 11): a 3xx
  from the link API now raises `SiteRequestError` with the redacted
  `Location` (and is retried by the resolver loop) instead of a
  misleading "API did not return JSON" `LinkError`. Catalogue and
  season pages adopt the final URL after redirects for later
  relative resolution (season links, the link API origin), and an
  https->http downgrade redirect to the same host is refused there
  before any cleartext (http) request is made, like in
  `find_site_url`. Search and new-episode cards resolve
  against the final response URL when it is usable, falling back to
  the site URL when it is unavailable, invalid, or such a downgrade.
  Assumed contract: a catalogue/season final URL that is not a valid
  page URL (query, fragment, reshaped season path) is not adopted;
  the fetched page is still used.
- Catalogue/provider parsing is linear on trapped pages (tour 3
  vague 1 point 1): `panneauAnime` season calls are scanned with
  bounded arguments instead of a regex that took 34 s on 20 KiB of
  unclosed calls, the `oe-infos` block, the synopsis paragraph and
  provider anchors are read with `HTMLParser`, and the pagination
  stack no longer rescans itself on orphan end tags. Assumed
  contracts: a season name/link over 512 characters is skipped
  (the next call still parses), and provider anchor text is read
  up to 1024 characters.
- Fake season/episode markers are ignored (tour 3 vague 1
  point 2): `panneauAnime` and `resetListe` occurrences inside
  comments or strings (including template literals) no longer
  create seasons or episode names; a page carrying only such
  fake markers is treated as having none, instead of parsing
  the commented or quoted text as real data.
- Search and new-episode card URLs are validated (tour 3
  vague 1 point 3): a search card whose image URL is invalid
  (for example a `javascript:` URL) is skipped with a warning,
  while a valid image URL is kept and resolved absolute;
  `new_episodes()` page URLs are returned without query or
  fragment, so card variants differing only there share one
  `page_url`.
- `find_site_url()` refuses an https->http downgrade to the
  same host (tour 3 vague 1 point 4): a provider redirect or
  link that would drop from https to http on the same host --
  including an intermediate hop, a cached URL, a trailing-dot
  hostname, or a hop laundered back to https -- is refused
  before any cleartext (http) request is made, instead of
  being followed; a cross-host http target is still allowed.
- A download that produced its file before a retryable
  failure is credited (tour 3 vague 1 point 5): when a retry,
  or the next player, runs after an attempt wrote the output
  file and then failed, that file counts as the download output
  instead of being ignored; pre-existing neighbouring files
  alone do not count.
- The RSS example only emits an `<enclosure>` when the release image
  is a non-empty absolute http(s) URL; empty, relative or
  other-scheme image URLs are omitted instead of producing an
  unusable enclosure. The downloader's fatal message now reads
  "wasn't handled" (revue 2 point 5).
- Percent-encoded traversal is refused, not just literal `..`:
  a segment that percent-decodes (repeatedly, failing closed past
  5 rounds) to `.`/`..` or contains an encoded `/` or `\` is
  rejected in public URLs, skipped in catalogue season links, and
  rejected in `episode_path` templates (`ConfigError` at config
  load, `ValueError` in the downloader); in site-provided download
  names it is neutralized instead of being written as-is. Assumed
  contract: an encoded separator is never a literal name character
  here, while legitimate escapes decoding to neither (`100%25`,
  `50%2e5`) stay accepted (tour 2 vague 1 point 3).
- `new_episodes()` validates homepage card URLs: the page URL must
  be a public http(s) URL on the site origin (scheme and
  host/port), and the image URL, when present, must be a public
  http(s) URL but may be cross-origin; it is returned absolute
  (a relative href is resolved against the site, a missing image
  stays `""`). A card failing either check is skipped with a
  warning instead of being yielded or failing the whole listing.
  Assumed contract: a cross-origin page link is treated as
  trapped/invalid even if it were a legitimate mirror, while a
  cross-origin image is accepted (tour 2 vague 1 point 4).
- A season language whose episode names cannot be parsed is
  skipped with a warning while another language contributes
  episodes, instead of failing the whole season; when no language
  contributes, the first such `EpisodeDataUnavailableError` still
  raises. Kept names are re-parsed against the survivors' widest
  player list, so the dropped language does not pad them
  (tour 2 vague 2 point 5).
- Episode-page parsing ignores fake `epsJeton`, `epsN` and
  `epsOrdreFinal` declarations inside JavaScript strings, comments
  and regex literals: declarations are located on a masked view
  (string/comment/regex contents blanked) and real values are read
  from the source. A page carrying only a fake token or array
  still raises `LinkError` as missing (tour 2 vague 2 point 6).
- Comment stripping before season/episode name parsing is
  quote-aware: `/* ... */` and `<!-- ... -->` inside a quoted
  season or episode name are preserved, real comments are still
  removed, and an apostrophe in page text does not shelter a
  following real comment (tour 2 vague 2 point 7).
- Response bodies fetched through the HTTP seam are streamed and
  capped at 10 MiB decoded: a larger body raises a clear
  `SiteRequestError` instead of being loaded whole into memory,
  and bodies of responses that will be retried are not read.
  `lien:` identifiers are bounded to 20 ASCII digits, and server
  fields copied into error messages (API `erreur`, `Retry-After`)
  are truncated after 200 characters. Assumed contract: the cap
  is a hard refusal, not a truncation -- an oversized body raises
  without retry, and a `lien:` ID over 20 digits is an invalid
  `LinkError`; the cap covers the site GET seam only, not player
  or yt-dlp downloads (tour 2 point 8).
- Public collections are copied defensively instead of aliased:
  `Catalogue` collection arguments, `Languages` player lists (at
  construction and on assignment), `Episode.languages`, the pages
  returned by `Season.get_all_pages()`, and the fresh episodes
  (with copied player lists) from each `Season.episodes()` call,
  so mutating the caller's or a returned collection does not
  corrupt the object or the cached rows. Assumed contract: the
  copies cover those collections, not every reachable object, and
  the public attributes stay mutable. An unknown language is now
  a clear `ValueError` -- `Catalogue` construction and
  `fancy_name` for an unknown `Lang`, `Languages` assignment,
  `availables` and candidate resolution for an unknown `LangId` --
  instead of a bare `KeyError`. `Episode` hashing uses only
  series/season/name/index, so it stays stable when player lists
  mutate; equality still compares every field
  (tour 2 vague 2 point 9).
- Config rendering escapes DEL (U+007F) as `\u007F` in TOML
  strings, so a legacy config carrying a DEL migrates to a file
  that reads back instead of one that is backed up and reset,
  losing the kept settings (tour 2 point 10).
- A download preflight `OSError` is isolated per episode: failing
  to resolve one episode's output path, to scan/remove a
  pre-existing empty exact output, or an `OSError` raised by its
  download marks only that episode `False`; the other episodes
  still run and the partial results keep the input order.
  Assumed distinction: an `episode_path` escaping
  `download_path` (`ValueError`) still refuses the whole batch
  before anything downloads, as a config error
  (tour 2 vague 2 point 11).
- A rate limit no longer loses the partial summary:
  `multi_download` lets in-flight downloads settle, prints which
  episodes downloaded and which did not, then re-raises
  `RateLimitedError` instead of returning a partial list; the
  play menu stops at the rate-limited episode, prints what
  played, failed and never ran, and re-raises
  (tour 2 vague 2 point 12).
- CI and release are bounded and lock-faithful: test and quality
  jobs install with `uv sync --locked`, the lowest-direct job
  first asserts the committed lock with `uv lock --check` (it
  cannot combine `--locked` with the lowest-direct resolution),
  every job has a timeout (20 minutes, 10 for publishing), and
  the publish tag/version check runs `uv run --no-sync` so it
  does not sync the project and dev dependencies
  (tour 2 point 13).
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
- The built-in preferred player hostnames now rank resolved URLs
  when downloading and playing instead of being ignored; the
  ranking is a constant, not a `[players_hostname]` setting.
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
- Config value types are validated at load: a wrongly typed kept
  value (`download = "false"`, an `episode_path` with an unknown
  placeholder) fails immediately with a `ConfigError` naming the
  field, instead of misbehaving or crashing later. Removed and
  unknown keys in a legacy file do not fail: migration drops them
  (see above).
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
- Error messages never show the query string of a `lien.php` URL,
  so its access token cannot leak into logs or bug reports, and a
  definitive link-resolution failure is no longer retried
  (vague 1 point 1).
- URL redaction is extended to more display paths (revue 1
  point 2, tour 2 point 2):
  `_safe_url` strips userinfo, query and fragment and turns a
  malformed URL into a placeholder instead of raising; player
  URLs in downloader/player/episode logs and errors, constructor
  errors, `find_site_url`, search and season-link logs, and the
  synchronous episode resolution warning go through it. The
  resolved site origin and its cache are rebuilt from
  hostname/port only (a pre-existing cache is rewritten clean),
  and yt-dlp retry messages have embedded http(s) URLs redacted
  before logging. Kept yt-dlp log records (from `YoutubeDL.py`)
  likewise have embedded http(s) or protocol-relative URLs in
  their message and arguments redacted, and `new_episodes()`
  skip warnings show card page/image URLs through `_safe_url`
  (revue 2 point 1). This covers the paths listed here; it is
  not a promise that every URL-shaped string in every log line
  is redacted.
- Search and catalogue parsing skip trapped cards, and season
  links that are not relative are ignored instead of being
  followed (vague 1 point 2).
- Direct player URLs are validated before they are consumed by
  the player or downloader (vague 1 point 3).
- Giant integers embedded in site HTML are bounded before `int()`
  conversion, so a hostile or broken page cannot force an
  arbitrarily large integer parse in search or link handling
  (vague 1 point 4).
- The CLI reports ordinary errors as a clean message without a
  Python traceback (vague 1 point 5).
- Download path segments are capped at 200 bytes, and the reserved
  Windows names `CONIN$` and `CONOUT$` are avoided like the other
  reserved device names (vague 1 point 6).
- A season language page answering HTTP 410 Gone is skipped like
  a 404, so one removed language no longer fails the whole
  season; HTTP 403 remains fatal (vague 2 point 8).
- Episode parsing is quote-aware, keeps the last matching call
  when a page repeats it, and decodes `eps` arrays with
  `raw_decode` instead of a fragile split (vague 2 point 9).
- Public URLs go through one shared validator: userinfo, dot
  segments, embedded spaces and bare (unbracketed) IPv6 hosts are
  refused with a clear error wherever a catalogue, season or
  player URL is accepted (vague 2 point 10).
- Catalogue news text is HTML-entity decoded, and the mature
  (`public averti`) warning is only matched inside its own alert
  block, bounded in length (vague 2 point 11).
- New-episode cards are kept when language flags repeat or the
  relative time is in the future, instead of being dropped
  (vague 2 point 14).
- The examples are corrected (vague 2 point 15): the RSS example
  escapes its XML text, emits a stable `guid` and RFC 822 dates;
  `scan_catalogue.py` caps catalogue scans at 5 concurrent fetches
  and isolates per-catalogue failures; `run_cli_(for_debugging).py`
  propagates the CLI exit code.
- The examples no longer hide bad data or partial failure
  (tour 2 vague 3 point 18): the RSS example strips characters
  that are illegal in XML 1.0 (control characters, lone
  surrogates, U+FFFE/U+FFFF) before escaping, so the feed stays
  parseable, and `scan_catalogue.py` exits non-zero when any
  catalogue scan fails while still printing every result.
- Download success requires a non-empty, non-sidecar file at the
  exact output name, produced or changed by the current attempt:
  an untouched pre-existing file, an empty video, sidecars alone
  and infix neighbours (for example `Episode 1.sample.mkv`) are
  failures, and sidecars and neighbours are never deleted.
  Assumed contract: a valid file already at the exact output
  name does not count as downloaded by this call and is left
  untouched, while an empty exact known-media output is removed
  before a try (revue 1 point 1, completed tour 2 vague 1
  point 1).
- Catalogue and episode counters are bounded at 9 digits:
  `episode_count` and `chapter_count` return `None`, and
  `season_number` falls back to 0, when the site serves a longer
  digit run, instead of feeding it unbounded to `int()`
  (revue 1 point 3).
- Episode-page parsing ignores JavaScript comments (a fake
  `var epsN` inside a comment is not parsed, while `//` inside a
  quoted URL is preserved) and accepts comma declarators
  (`var eps1 = [...], eps2 = [...];`); `episode_path` placeholders
  with attribute or index access (`{series.__class__}`,
  `{series[0]}`) are rejected like conversions and format specs
  (revue 1 point 5).

### Removed

- **Breaking:** dead helpers were removed (vague 3 point 19):
  `play_episode` and its `PlayableEpisode` protocol from
  `anime_sama_api.cli.internal_player` (use `play_url` on a
  resolved URL; the CLI play menu keeps its own sequencing), and
  `filter_literal` and `split_and_strip` from
  `anime_sama_api.utils`. Code importing any of these names must
  drop the import.
- **Breaking:** `"pal"` was removed from the `FlagId` literal in
  `anime_sama_api.langs` (and from `flagid2lang`): it mapped to no
  language the site serves. Code annotating or constructing
  `FlagId` values must not use `"pal"` (vague 3 point 19).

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
