# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Changed

- The `SiteRequestError` exception contract is documented in its
  docstring: catalogue, search, and homepage failures raise
  `SiteRequestError`, which remains catchable as `httpx.HTTPError`.

### Fixed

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
