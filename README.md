# Anime-Sama API

An API for Anime-Sama, with a CLI to download or play episodes.

This project is the maintained fork of
[Sky-NiniKo/anime-sama_api](https://github.com/Sky-NiniKo/anime-sama_api),
developed with the upstream maintainer's authorization. The upstream
pull request #29 was closed cleanly, and this fork is the active,
maintained version of the project. It is published on
PyPI as `anime-sama-cli-api`.

## Installation

Requirements:

- Python **3.11** or higher

For the Python API only:

```bash
pip install anime-sama-cli-api
```

For the CLI (downloader and player included), install the `cli` extra
instead:

```bash
pip install 'anime-sama-cli-api[cli]'
```

Isolated installs work too, for example with pipx or uv:

```bash
pipx install 'anime-sama-cli-api[cli]'
uv tool install 'anime-sama-cli-api[cli]'
```

## CLI usage

Run the CLI:

```bash
anime-sama
```

The CLI is interactive: it asks for an anime name, then lets you pick
a result and its season(s). With a single season selected, you then
pick the episode(s) to process; with several seasons selected, every
episode of those seasons is processed.

By default, the selected episodes are downloaded. To play them
instead, set `download = false` in the configuration (see below):
each selected episode is then resolved and played in order in an
external player. The player is configured with
`internal_player_command` (default: `mpv`), and it must be installed
on your system — the CLI reports a clear error if the configured
player cannot be found.

Other flags:

```bash
anime-sama --help     # show usage
anime-sama --version  # show the installed version
```

## Configuration

The configuration file is created automatically on first launch. It
is deliberately minimal: it only contains `config_version`,
`prefer_languages`, `download_path`, `episode_path`, `download`,
`show_players` and `internal_player_command`. Its location depends
on your platform:

- Linux: `~/.config/anime-sama_api/config.toml`
- Windows: `%LOCALAPPDATA%\anime-sama_api\config.toml`
- macOS: `~/Library/Application Support/anime-sama_api/config.toml`

Only that platform location is read: a `./config.toml` in the
current directory is ignored, so running the CLI from a folder
someone else prepared cannot change your settings (for example the
player command).

Every other setting is a built-in constant in the code, applied
in memory only; there is no packaged defaults file to edit.

If you already have a configuration file from an older version, the
first launch after updating migrates it once to this minimal
format: your values for the settings above are kept, any other
keys are dropped, and the original file is saved next to it as a
dated `.bak` backup before anything is rewritten. A file that is
already up to date is never rewritten. If the file is corrupted
(for example, invalid TOML), it is saved as a dated `.bak` backup,
replaced by a clean minimal default, and a warning is printed.

A configuration that cannot be used (for example, an invalid value
for one of the settings below) raises `ConfigError`, a `ValueError`
subclass importable from the package root:
`from anime_sama_api import ConfigError`. The CLI itself reports it
and exits with code 1; the root export is for programmatic use, and
importing it does not require the `[cli]` extra.

Main settings in the file:

- `config_version`: marks the configuration format version; the CLI
  uses it to decide whether a one-time migration is needed.
- `prefer_languages`: languages in preference order (default:
  `["VOSTFR"]`).
- `download_path`: where downloads are written.
- `episode_path`: how downloads are organized, using `{series}`,
  `{season}`, `{episode}` and `{release_year_parentheses}`. The
  template must stay inside `download_path`: `..` segments and
  absolute paths are rejected with a clear configuration error.
- `download`: `true` downloads the selected episodes, `false` plays
  them.
- `show_players`: controls whether players are shown.
- `internal_player_command`: the external player used in play mode
  (default: `"mpv"`). It accepts a string or a TOML list of strings;
  in string form, program paths containing spaces (for example
  `C:\Program Files\mpv.exe`) and quoted arguments such as
  `--title="a b"` are kept as single tokens.

## Python API

### Asynchronous usage

```python
import asyncio

from anime_sama_api import AnimeSama, find_site_url


async def main() -> None:
    site_url = await find_site_url()
    if site_url is None:
        raise RuntimeError("Could not resolve the Anime-Sama site URL")

    async with AnimeSama(site_url) as anime_sama:
        catalogues = await anime_sama.search("Naruto")
        seasons = await catalogues[0].seasons()
        episodes = await seasons[0].episodes()

        async for url in episodes[0].aconsume_player(["VOSTFR"]):
            print(url)
            break


asyncio.run(main())
```

`Catalogue.page()` caches the catalogue page HTML: once it is
fetched, plain `page()` and `seasons()` calls issue no new request.
`seasons()` itself caches nothing: it reparses the cached page on
every call and returns a new list of new `Season` objects each time,
so a returned season's own episode cache does not carry over to the
next `seasons()` call. `Season.episodes()` likewise caches its
language pages, not the `Episode` objects it returns. Pass
`refresh=True` (for example
`await catalogues[0].seasons(refresh=True)`) to drop the cached page
(or remembered definitive failure) and refetch it;
`seasons(refresh=True)` then rebuilds the seasons from the fresh
page. A failed refresh never serves the stale page: a definitive
failure (4xx except 408/429) is remembered and re-raised by plain
calls without a new request until the next refresh, while a failure
that is not definitive is not remembered, so the next plain call
retries.

`find_site_url()` resolves the current Anime-Sama domain through the
provider (`https://anime-sama.pw/` by default), so your code does not
need to hard-code a domain that may move.

`AnimeSama.new_episodes()` returns `EpisodeRelease` items, and
player resolution can raise `LinkError` (its subclass
`RateLimitedError` on a persistent HTTP 429). All three are
importable from the package root:
`from anime_sama_api import EpisodeRelease, LinkError, RateLimitedError`.

`Catalogue` and `Season` page URLs must be absolute http(s) URLs
with a page path (no query or fragment); an invalid URL raises a
clear `ValueError` at construction. An unknown language ID coming
from the site is ignored with a warning instead of crashing
episode access.

Catalogues returned by `AnimeSama.search()` share the parent's HTTP
client: closing the parent (`aclose()` or leaving its `async with`
block) closes that client, and a later fetch through such a catalogue
raises `SiteRequestError` instead of httpx's raw `RuntimeError`. Keep
the parent open while using its catalogues (an already cached
catalogue page is still served without a request). A client you
inject yourself is never closed by the library.

### Synchronous usage

Once you have an `Episode`, player URLs can also be obtained
synchronously:

```python
url = episode.best(["VOSTFR"])  # first URL, or None

for url in episode.consume_player(["VOSTFR"]):
    print(url)
```

For episodes backed by deferred players, these calls resolve the
player references synchronously, which performs network I/O and
blocks until resolution completes. The synchronous bridge resolves
through a fresh HTTP client, so a transport or headers injected into
the episode's client are not carried over. In asynchronous code,
prefer `aconsume_player()`, which resolves lazily on the episode's
own client without blocking the event loop.

Both `consume_player()` and `aconsume_player()` accept
`ban_players=[...]` (hostnames to drop) and
`prefer_players=[...]` (hostnames to rank first within each
language). On `aconsume_player()` `prefer_players` is keyword-only,
so the positional `ban_players` argument keeps its meaning; setting
it resolves every candidate of a language before yielding that
language's URLs.

## For developers

Requirements:

- git
- [uv](https://docs.astral.sh/uv/#installation)

Clone and install locally:

```bash
git clone https://github.com/Mathieux83/anime-sama_api.git
cd anime-sama_api
uv sync --all-extras --dev
```

Run the CLI from the checkout:

```bash
uv run anime-sama
```

Run the full test suite — offline tests plus live tests against the
real Anime-Sama site, which must be reachable:

```bash
uv run pytest tests
```

Run only the offline tests:

```bash
uv run pytest tests -m "not live"
```

Run only the live tests:

```bash
uv run pytest tests -m live
```

In CI (the `CI` environment variable is set, as on GitHub Actions) the
live tests are deselected automatically, so CI stays deterministic and
offline; an explicit `-m` expression is always honoured.

On Windows PowerShell, these shortcuts can be added to your profile:

```powershell
function test-all { uv run pytest tests }
function test-offline { uv run pytest tests -m "not live" }
```

Update a local checkout by running, in the `anime-sama_api` folder:

```bash
git pull
```

## Contribution

Contributions are welcome. Please open a PR for **one change only**,
and explain the motivation behind it: a focused PR is easier to
review, test, and revert if needed. "Various improvements" PRs will
be asked to split; grouped typo fixes or cleanups are fine.

See [GLOSSARY.md](GLOSSARY.md) for the project's vocabulary and
[CHANGELOG.md](CHANGELOG.md) for release notes.
