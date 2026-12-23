# Glossary

Terms used in this project's code, tests, and changelog.

## Provider

The stable entry point used to locate Anime-Sama:
`https://anime-sama.pw/` by default (the default `provider_url`,
not a user configuration key). The provider page links to the
current site, so clients resolve the site URL through it instead
of hard-coding a domain that may move.
See `find_site_url` in `anime_sama_api/top_level.py`.

## Transfer page

An intermediate page announcing that the site has moved (for example
a "transfert vers …" page, or a meta-refresh / JavaScript redirect).
It is a normal 200 page, not an HTTP redirect, so `find_site_url`
explicitly crosses it to reach the destination origin.

## Site URL

The current origin of the Anime-Sama site (scheme + host + `/`), as
returned by `find_site_url()` and passed to `AnimeSama(site_url)`.
All catalogue, search, and homepage requests are built from it.

## Last valid URL cache

The `last_site_url.json` file in the platform cache directory
(`user_cache_dir("anime-sama_api")`). `find_site_url` writes the
resolved site URL there on success; when the provider chain cannot
be resolved, the cached URL is revalidated against the live homepage
before being used as a fallback. A maintenance page never falls back
to the cache.

## Seam

The single shared path for site GETs: `site_http.get_with_retries`.
Catalogue, search, homepage, season, and link-resolver requests all
go through it, so retries (transport errors, 5xx, 408/429 with
`Retry-After`), timeouts, and error reporting behave identically
everywhere.

## Package-internal interface

A non-underscore name defined in a sibling module (`site_http`,
`utils`, `link_resolver`, `season`, ...) is shared inside the
package: other `anime_sama_api` modules may import it
(`safe_url`, `page_js_views`, `validated_page_url`, ...). It is
not public API -- the public surface is only what
`anime_sama_api/__init__.py` exports in `__all__` -- and it may
change without notice. An underscore name is private to its own
module: no sibling module imports it (tests may still reach one
for white-box checks). The shared helpers stay in the module that
owns their concept instead of a dedicated `urls`/`page_js` module:
`page_js_views` depends on the JS scanner `parse_page` also uses
in `link_resolver`, and `site_http`/`utils` already are the
shared-helper modules, so moving them would churn hundreds of
lines for no behaviour change (audit tour 4, point 16).

## Deferred players

Episode player references that are not direct URLs yet: `lien:`
references stored in a `DeferredPlayers` list and resolved on demand
through the `LinkResolver` (the Anime-Sama link API). Asynchronously,
`Episode.aconsume_player()` resolves them lazily; synchronously,
`Episode.best()` / `consume_player()` resolve them through a bridge
that runs the resolution to completion (in a worker thread when an
event loop is already running). Resolution failures are skipped with
a warning, except rate limiting, which propagates.

## Live test

A test marked with the `live` pytest marker that hits the real
Anime-Sama site. Live tests resolve the current site through
`find_site_url` instead of hard-coding a domain, and are part of the
default local run (`uv run pytest tests`); under CI (the `CI`
environment variable is present) they are deselected automatically so
CI stays deterministic and offline, unless an explicit `-m` expression
is given (`uv run pytest tests -m "not live"` for an offline-only
local run).

## Definitive failure vs transient failure

A **definitive failure** is an HTTP 4xx status other than 408/429:
retrying cannot fix it, error messages do not suggest trying again
later, and `Catalogue.page()` remembers it instead of re-issuing the
GET. A **transient failure** — transport errors, 5xx, and 408/429
responses — may heal: the seam retries it with backoff (honouring
`Retry-After` for 408/429), and it is never remembered, so a later
call can recover once the site is back. A **residual 3xx** (a 3xx
left after the redirects httpx follows, such as a 300 or a 302
without `Location`) is neither: the seam does not retry it and
returns it immediately, and consumption paths reject it with an
error naming its `Location` header (or its absence) and suggesting
`find_site_url`, since its body is never a usable page. It is not
remembered either. See `is_definitive_failure`,
`is_redirect_status`, and `error_for_response` in
`anime_sama_api/site_http.py`.
