"""Public API surface and package hygiene.

Aliasing and copy semantics of public objects, root exports and
async/sync parity, package-internal seams, global-state hygiene, and
lean-cut guards that keep dead surface removed without changing
behaviour.
"""

import ast
import asyncio
import ctypes
import dataclasses
import inspect
import io
import json
import logging
import subprocess
import sys
import threading
from collections.abc import Callable, Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast, get_args

import httpx
import pytest

import anime_sama_api
import anime_sama_api.cli as cli_package
import anime_sama_api.cli.downloader as downloader_module
from anime_sama_api import (
    EpisodeRelease,
    LinkError,
    RateLimitedError,
    link_resolver,
    season,
    site_http,
    utils,
)
from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli import config as config_module
from anime_sama_api.cli import downloader, internal_player
from anime_sama_api.cli import utils as cli_utils
from anime_sama_api.cli.downloader import LazyEpisode
from anime_sama_api.cli.error_handling import Reaction, how_to_react, reaction_to
from anime_sama_api.episode import DeferredPlayers, Episode, Languages, Players
from anime_sama_api.langs import FlagId, flagid2lang
from anime_sama_api.link_resolver import LinkError as ResolverLinkError
from anime_sama_api.link_resolver import (
    LinkResolver,
    parse_page,
)
from anime_sama_api.link_resolver import RateLimitedError as ResolverRateLimitedError
from anime_sama_api.season import Season, SeasonLangPage
from anime_sama_api.top_level import (
    AnimeSama,
    _checked_types,
    _next_url,
    find_site_url,
)
from anime_sama_api.top_level import EpisodeRelease as TopLevelEpisodeRelease
from tests.helpers import make_episode, make_sleep_recorder

pytest_plugins = ("pytest_asyncio",)


# --- API aliasing ---


CATALOGUE_URL = "https://example.test/catalogue/test/"
SEASON_URL = "https://example.test/catalogue/test/saison1/"
LANG_COUNT = 9


def test_catalogue_constructor_copies_collections():
    alternative_names = ["Alt"]
    genres = ["Action"]
    types = {"Anime"}
    languages = {"VF"}
    catalogue = Catalogue(
        CATALOGUE_URL,
        name="Test",
        alternative_names=alternative_names,
        genres=genres,
        types=cast(Any, types),
        languages=cast(Any, languages),
    )
    alternative_names.append("Injected")
    genres.clear()
    types.add("Film")
    languages.add("VOSTFR")
    assert list(catalogue.alternative_names) == ["Alt"]
    assert list(catalogue.genres) == ["Action"]
    assert catalogue.types == {"Anime"}
    assert catalogue.languages == {"VF"}
    catalogue.genres.append("Drama")
    catalogue.languages.add("VCN")
    assert genres == []
    assert languages == {"VF", "VOSTFR"}


def test_catalogue_unknown_language_is_a_clear_error():
    with pytest.raises(ValueError, match="Unknown catalogue language.*'XX'"):
        Catalogue(CATALOGUE_URL, languages=cast(Any, {"XX"}))
    catalogue = Catalogue(CATALOGUE_URL, name="Test", languages={"VF"})
    catalogue.languages.add(cast(Any, "XX"))
    with pytest.raises(ValueError, match="Unknown catalogue language.*'XX'"):
        _ = catalogue.fancy_name


def test_languages_constructor_copies_players():
    players = Players(["https://a.test/1", "https://b.test/2"])
    source = {"vostfr": players}
    languages = Languages(cast(Any, source))
    players.append("https://c.test/3")
    source.clear()
    assert list(languages["vostfr"]) == ["https://b.test/2", "https://a.test/1"]
    languages["vostfr"].append("https://d.test/4")
    assert "https://d.test/4" not in players


def test_episode_copies_languages_and_is_hashable():
    players = Players(["https://a.test/1", "https://b.test/2"])
    languages = Languages(vostfr=players)
    episode = Episode(
        languages,
        series_name="Test",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )
    players.clear()
    languages.clear()
    assert list(episode.languages["vostfr"]) == [
        "https://b.test/2",
        "https://a.test/1",
    ]
    twin = Episode(
        Languages(vostfr=Players(["https://a.test/1", "https://b.test/2"])),
        series_name="Test",
        season_name="Saison 1",
        _name="Episode 1",
        index=1,
    )
    assert episode == twin
    assert hash(episode) == hash(twin)
    assert len({episode, twin}) == 1
    before = hash(episode)
    episode.languages["vostfr"].append("https://c.test/3")
    assert hash(episode) == before


def test_episode_fancy_name_unknown_language_is_a_clear_error():
    episode = Episode(Languages(vostfr=Players(["https://a.test/1"])), _name="Ep 1")
    dict.__setitem__(episode.languages, "xx", Players(["https://a.test/2"]))
    with pytest.raises(ValueError, match="Unknown language id.*'xx'"):
        _ = episode.fancy_name


def make_html():
    declarations = [
        f"var eps1 = {json.dumps(['lien:101', 'lien:102'])};",
        'var epsJeton = "fixture-token";',
        "var epsOrdreFinal = true;",
    ]
    return (
        '<script data-source="bdd">'
        + "".join(declarations)
        + "</script>"
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


def make_season(requests):
    def handler(request):
        requests.append(request.url.path)
        if request.url.path.endswith("/vostfr/"):
            return httpx.Response(200, text=make_html())
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client, Season(SEASON_URL, client=client)


@pytest.mark.asyncio
async def test_season_cache_survives_mutating_returned_pages():
    requests = []
    client, season = make_season(requests)
    async with client:
        pages = await season.get_all_pages()
        pages[0].html = "corrupted"
        pages[0].lang_id = cast(Any, "vf")
        pages.clear()
        again = await season.get_all_pages()
        assert [page.lang_id for page in again] == ["vostfr"]
        assert "lien:101" in again[0].html
        assert len(requests) == LANG_COUNT


@pytest.mark.asyncio
async def test_season_cache_survives_mutating_returned_episodes():
    requests = []
    client, season = make_season(requests)
    async with client:
        episodes = await season.episodes()
        assert isinstance(episodes[0].languages["vostfr"], DeferredPlayers)
        episodes[0].languages["vostfr"].append("lien:999")
        episodes[0].languages.clear()
        episodes.clear()
        again = await season.episodes()
        assert [list(e.languages["vostfr"]) for e in again] == [
            ["lien:101"],
            ["lien:102"],
        ]
        assert len(requests) == LANG_COUNT


# --- Targeted branches the coverage floor could not see ---


# --- season: vostfr flag -> missing language ---------------------------


def _season_html(refs: list[str], flag: str | None = None) -> str:
    banner = ""
    if flag is not None:
        banner = f'<img src="/img/flag_{flag}.png"><span> VOSTFR </span>'
    return (
        banner
        + '<script data-source="bdd">var eps1 = '
        + json.dumps(refs)
        + ';var epsJeton = "fixture-token";var epsOrdreFinal = true;</script>'
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


async def _run_season(pages: dict[str, str]):
    def handler(request: httpx.Request) -> httpx.Response:
        lang_id = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        if lang_id in pages:
            return httpx.Response(200, text=pages[lang_id])
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season("https://example.test/catalogue/test/saison1/", client=client)
        episodes = await season.episodes()
        lang_pages = await season.get_all_pages()
    return episodes, [page.lang_id for page in lang_pages]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("flag", "alias"),
    [("fr", "vf"), ("en", "va"), ("jp", "vj")],
)
async def test_vostfr_flag_aliases_missing_language(flag, alias):
    episodes, lang_ids = await _run_season(
        {"vostfr": _season_html(["lien:101"], flag=flag)}
    )
    assert lang_ids == ["vostfr", alias]
    assert list(episodes[0].languages["vostfr"]) == ["lien:101"]
    assert list(episodes[0].languages[alias]) == ["lien:101"]


@pytest.mark.asyncio
async def test_vostfr_flag_uppercase_still_maps():
    # The flag regex is case-insensitive; the captured id must be too.
    episodes, lang_ids = await _run_season(
        {"vostfr": _season_html(["lien:101"], flag="FR")}
    )
    assert lang_ids == ["vostfr", "vf"]
    assert list(episodes[0].languages["vf"]) == ["lien:101"]


@pytest.mark.asyncio
async def test_vostfr_flag_does_not_alias_when_language_already_present():
    # A real VF page exists: the flag language (VF) has a page of its
    # own, so no vf1 alias of the vostfr rows may be invented.
    episodes, lang_ids = await _run_season(
        {
            "vostfr": _season_html(["lien:101"], flag="fr"),
            "vf": _season_html(["lien:301"]),
        }
    )
    assert lang_ids == ["vf", "vostfr"]
    assert list(episodes[0].languages["vf"]) == ["lien:301"]
    assert "vf1" not in episodes[0].languages


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [None, "xx"])
async def test_vostfr_without_known_flag_stays_single_language(flag):
    episodes, lang_ids = await _run_season(
        {"vostfr": _season_html(["lien:101"], flag=flag)}
    )
    assert lang_ids == ["vostfr"]
    assert list(episodes[0].languages) == ["vostfr"]


# --- cli.utils: enable_terminal_colors ---------------------------------


class _FakeStdout(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


class _FakeFunc:
    """ctypes function stand-in: argtypes/restype are assignable."""

    def __init__(self, impl: Callable[..., object]) -> None:
        self._impl = impl
        self.argtypes: object = None
        self.restype: object = None

    def __call__(self, *args: object) -> object:
        return self._impl(*args)


def _fake_kernel32(*, get_mode: int = 1, set_mode: int = 1, calls=None):
    def get_std_handle(handle_id):
        if calls is not None:
            calls.append(("handle", handle_id.value))
        return 4242

    def get_console_mode(handle, mode_ref):
        if calls is not None:
            calls.append(("get", handle))
        ctypes.cast(mode_ref, ctypes.POINTER(ctypes.c_ulong)).contents.value = 0x10
        return get_mode

    def set_console_mode(handle, mode):
        if calls is not None:
            calls.append(("set", handle, mode))
        return set_mode

    return SimpleNamespace(
        GetStdHandle=_FakeFunc(get_std_handle),
        GetConsoleMode=_FakeFunc(get_console_mode),
        SetConsoleMode=_FakeFunc(set_console_mode),
    )


def test_enable_terminal_colors_without_tty(monkeypatch):
    monkeypatch.setattr(sys, "stdout", _FakeStdout(tty=False))
    assert cli_utils.enable_terminal_colors() is False


def test_enable_terminal_colors_without_stdout(monkeypatch):
    # pythonw / detached processes have no stdout: colors are simply
    # impossible, not a crash (the docstring says "when possible").
    monkeypatch.setattr(sys, "stdout", None)
    assert cli_utils.enable_terminal_colors() is False


def test_enable_terminal_colors_posix_tty(monkeypatch):
    monkeypatch.setattr(sys, "stdout", _FakeStdout(tty=True))
    monkeypatch.setattr(sys, "platform", "linux")
    assert cli_utils.enable_terminal_colors() is True


def test_enable_terminal_colors_windows_sets_vt_mode(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(sys, "stdout", _FakeStdout(tty=True))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        cli_utils.ctypes,
        "WinDLL",
        lambda name, use_last_error: _fake_kernel32(calls=calls),
        raising=False,
    )
    assert cli_utils.enable_terminal_colors() is True
    # STD_OUTPUT_HANDLE (-11 as unsigned DWORD), then mode | 4 (VT).
    assert calls == [("handle", 4294967285), ("get", 4242), ("set", 4242, 0x14)]


@pytest.mark.parametrize(
    ("get_mode", "set_mode"), [(0, 1), (1, 0)], ids=["get-fails", "set-fails"]
)
def test_enable_terminal_colors_windows_console_failure(
    monkeypatch, get_mode, set_mode
):
    monkeypatch.setattr(sys, "stdout", _FakeStdout(tty=True))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        cli_utils.ctypes,
        "WinDLL",
        lambda name, use_last_error: _fake_kernel32(
            get_mode=get_mode, set_mode=set_mode
        ),
        raising=False,
    )
    assert cli_utils.enable_terminal_colors() is False


def test_enable_terminal_colors_windows_dll_unavailable(monkeypatch):
    def no_dll(name, use_last_error):
        raise OSError("kernel32 unavailable")

    monkeypatch.setattr(sys, "stdout", _FakeStdout(tty=True))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(cli_utils.ctypes, "WinDLL", no_dll, raising=False)
    assert cli_utils.enable_terminal_colors() is False


# --- cli.utils: install_clean_prompts -----------------------------------


def _install_prompts(monkeypatch, answers, *, colors: bool):
    printed: list[str] = []
    queue = list(answers)

    def fake_input(*args: str, **kwargs: object) -> str:
        outcome = queue.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(cli_utils, "_blue_input_installed", False)
    monkeypatch.setattr(cli_utils, "safe_input", cli_utils._safe_input)
    monkeypatch.setattr(cli_utils, "input_func", fake_input)
    monkeypatch.setattr(
        cli_utils, "print_func", lambda text, end="\n": printed.append(text + end)
    )
    monkeypatch.setattr(cli_utils, "enable_terminal_colors", lambda: colors)
    stdout = _FakeStdout(tty=True)
    monkeypatch.setattr(sys, "stdout", stdout)
    cli_utils.install_clean_prompts()
    return printed, stdout, queue


def test_install_clean_prompts_strips_ansi_and_colors_input(monkeypatch):
    printed, stdout, queue = _install_prompts(monkeypatch, ["42"], colors=True)
    result = cli_utils.safe_input("\x1b[0;34mChoose\x1b[0m: ", int)
    assert result == 42
    assert printed == ["Choose: "]
    assert stdout.getvalue() == "\x1b[0;34m\x1b[0m"
    assert queue == []


def test_install_clean_prompts_is_idempotent(monkeypatch):
    _printed, stdout, _queue = _install_prompts(monkeypatch, ["x"], colors=True)
    safe_input, input_func = cli_utils.safe_input, cli_utils.input_func
    cli_utils.install_clean_prompts()
    assert cli_utils.safe_input is safe_input
    assert cli_utils.input_func is input_func
    # One blue wrapper only: a second install must not stack escapes.
    assert cli_utils.input_func() == "x"
    assert stdout.getvalue() == "\x1b[0;34m\x1b[0m"


def test_install_clean_prompts_without_colors_writes_no_ansi(monkeypatch):
    printed, stdout, _queue = _install_prompts(monkeypatch, ["7"], colors=False)
    assert cli_utils.safe_input("\x1b[31mN\x1b[0m: ", int) == 7
    assert printed == ["N: "]
    assert stdout.getvalue() == ""


def test_install_clean_prompts_resets_color_when_input_raises(monkeypatch):
    _printed, stdout, _queue = _install_prompts(monkeypatch, [EOFError()], colors=True)
    with pytest.raises(EOFError):
        cli_utils.input_func()
    assert stdout.getvalue() == "\x1b[0;34m\x1b[0m"


# --- top_level: transfer pages and provider chain -----------------------

HOMEPAGE = (
    "<html><head><title>Anime-Sama</title></head>"
    '<body><a href="/catalogue/">Catalogue</a></body></html>'
)
PROVIDER_PAGE = '<a href="https://anime-sama.to/transfert/">Acceder a Anime-Sama</a>'


async def _find_site_url(tmp_path, pages: dict[tuple[str, str], httpx.Response]):
    _delays, fake_sleep = make_sleep_recorder()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return pages.get(
            (request.url.host, request.url.path),
            httpx.Response(404, text="unknown"),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        url = await find_site_url(
            client, cache_path=tmp_path / "last_site_url.json", sleep=fake_sleep
        )
    return url, requests


def _chain(transfer_page: str) -> dict[tuple[str, str], httpx.Response]:
    return {
        ("anime-sama.pw", "/"): httpx.Response(200, text=PROVIDER_PAGE),
        ("anime-sama.to", "/transfert/"): httpx.Response(200, text=transfer_page),
        ("anime-sama.tv", "/"): httpx.Response(200, text=HOMEPAGE),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "transfer_page",
    [
        # JS var: same-host candidate first must be skipped.
        (
            '<script>var old = "https://anime-sama.to/transfert/";'
            'var destination = "https://anime-sama.tv/";</script>'
        ),
        # Host named in text only, no JS var.
        "<html><body>Transfert vers anime-sama.tv</body></html>",
        # Plain JS redirect.
        '<script>location.href = "https://anime-sama.tv/";</script>',
        # Last resort: cross-host anime-sama anchor, after same-host
        # and foreign anchors that must not be picked.
        (
            '<a href="https://anime-sama.to/x">ancien</a>'
            '<a href="https://evil.test/">ailleurs</a>'
            '<a href="https://anime-sama.tv/">nouveau</a>'
        ),
    ],
    ids=["js-var-skips-same-host", "host-text", "js-location", "anchor"],
)
async def test_find_site_url_crosses_transfer_page_variants(tmp_path, transfer_page):
    url, requests = await _find_site_url(tmp_path, _chain(transfer_page))
    assert url == "https://anime-sama.tv/"
    assert [request.url.host for request in requests] == [
        "anime-sama.pw",
        "anime-sama.to",
        "anime-sama.tv",
    ]


@pytest.mark.asyncio
async def test_find_site_url_follows_meta_refresh_to_transfer(tmp_path):
    pages = _chain('<script>var destination = "https://anime-sama.tv/";</script>')
    pages[("anime-sama.pw", "/")] = httpx.Response(
        200,
        text='<meta http-equiv="refresh" '
        'content="0; url=https://anime-sama.to/transfert/">',
    )
    url, requests = await _find_site_url(tmp_path, pages)
    assert url == "https://anime-sama.tv/"
    assert len(requests) == 3


@pytest.mark.asyncio
async def test_find_site_url_provider_cycle_returns_none(tmp_path):
    pages = {
        ("anime-sama.pw", "/"): httpx.Response(
            200, text='<a href="https://a.test/">Acceder a Anime-Sama</a>'
        ),
        ("a.test", "/"): httpx.Response(
            200, text='<script>location.href = "https://b.test/";</script>'
        ),
        ("b.test", "/"): httpx.Response(
            200, text='<script>location.href = "https://a.test/";</script>'
        ),
    }
    url, requests = await _find_site_url(tmp_path, pages)
    assert url is None
    assert [request.url.host for request in requests] == [
        "anime-sama.pw",
        "a.test",
        "b.test",
    ]


@pytest.mark.asyncio
async def test_find_site_url_redirect_back_to_visited_returns_none(tmp_path):
    pages = {
        ("anime-sama.pw", "/"): httpx.Response(
            200, text='<a href="https://a.test/start">Acceder a Anime-Sama</a>'
        ),
        ("a.test", "/start"): httpx.Response(
            302, headers={"Location": "https://anime-sama.pw/"}
        ),
    }
    url, requests = await _find_site_url(tmp_path, pages)
    assert url is None
    # Provider, a.test, then the redirect target re-fetched by httpx
    # before the visited check rejects it.
    assert [request.url.host for request in requests] == [
        "anime-sama.pw",
        "a.test",
        "anime-sama.pw",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_page",
    [
        # Next URL is the page itself: stop instead of looping.
        '<script>location.href = "https://anime-sama.pw/";</script>',
        # No next URL at all.
        "<html><body>parked</body></html>",
    ],
    ids=["self-redirect", "no-next-url"],
)
async def test_find_site_url_dead_end_returns_none(tmp_path, provider_page):
    pages = {("anime-sama.pw", "/"): httpx.Response(200, text=provider_page)}
    url, requests = await _find_site_url(tmp_path, pages)
    assert url is None
    assert len(requests) == 1


# --- link_resolver: generic-exception retry -----------------------------

PAGE_URL = "https://example.test/saison1/vostfr/"
PAGE_HTML = (
    '<script data-source="bdd">var eps1 = ["lien:12"];'
    'var epsJeton = "fixture-token";</script>'
)


def _make_resolver(client, fake_sleep) -> LinkResolver:
    resolver = LinkResolver(client, PAGE_URL, sleep=fake_sleep)
    resolver.data = parse_page(PAGE_HTML)
    return resolver


@pytest.mark.asyncio
async def test_resolve_retries_generic_exception_then_succeeds():
    delays, fake_sleep = make_sleep_recorder()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) < 3:
            raise RuntimeError("transport exploded")
        return httpx.Response(200, json={"u": "https://video.test/2"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = _make_resolver(client, fake_sleep)
        assert await resolver.resolve("lien:12") == "https://video.test/2"

    assert len(requests) == 3
    assert delays == [1, 3]


@pytest.mark.asyncio
async def test_resolve_persistent_generic_exception_reraises_original():
    delays, fake_sleep = make_sleep_recorder()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise RuntimeError("transport exploded")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = _make_resolver(client, fake_sleep)
        with pytest.raises(RuntimeError, match="transport exploded"):
            await resolver.resolve("lien:12")

    assert len(requests) == 3
    assert delays == [1, 3]


@pytest.mark.asyncio
async def test_resolve_generic_retry_then_terminal_error_stops():
    delays, fake_sleep = make_sleep_recorder()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            raise RuntimeError("transport exploded")
        return httpx.Response(200, json={"erreur": "absent"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        resolver = _make_resolver(client, fake_sleep)
        with pytest.raises(LinkError, match="absent"):
            await resolver.resolve("lien:12")

    assert len(requests) == 2
    assert delays == [1]


# --- Lean dedup, bounded season Retry-After ---


@pytest.mark.asyncio
async def test_season_retry_after_header_is_truncated():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "9" * 5000})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(
            "https://example.test/catalogue/series/saison1/",
            client=client,
            sleep=fake_sleep,
        )
        with pytest.raises(RateLimitedError) as caught:
            await season.episodes()

    message = str(caught.value)
    assert message.startswith("Rate limited while loading HTML. Retry-After: ")
    assert "truncated" in message
    assert len(message) <= 300


def test_transfer_anchor_with_markup_and_entities_still_detected():
    response = httpx.Response(
        200,
        text=(
            '<a href="https://example.test/next/">'
            "<span>ACCEDER</span> &#224; <b>Anime-Sama</b></a>"
        ),
        request=httpx.Request("GET", "https://provider.test/"),
    )
    assert _next_url(response) == "https://example.test/next/"


def test_checked_types_warns_once_per_unknown_with_safe_url(caplog):
    url = "https://user:secret@example.test/catalogue/x/?token=abc"
    with caplog.at_level(logging.WARNING, logger="anime_sama_api.top_level"):
        checked = _checked_types(["Anime", "Bogus", "Film"], url)

    assert checked == ["Anime", "Film"]
    assert "Bogus" in caplog.text
    assert "https://example.test/catalogue/x/" in caplog.text
    assert "secret" not in caplog.text
    assert "abc" not in caplog.text


# --- Root exports and async/sync parity ---


OUTCOMES = {
    "lien:11": "https://slow.test/11",
    "lien:12": "https://fast.test/12",
    "lien:13": "https://banned.test/13",
}


def test_episode_release_is_root_export():
    assert EpisodeRelease is TopLevelEpisodeRelease
    assert "EpisodeRelease" in anime_sama_api.__all__


def test_link_errors_are_root_exports():
    assert LinkError is ResolverLinkError
    assert RateLimitedError is ResolverRateLimitedError
    assert "LinkError" in anime_sama_api.__all__
    assert "RateLimitedError" in anime_sama_api.__all__
    assert issubclass(RateLimitedError, LinkError)


def test_aconsume_player_signature_matches_sync_names():
    sync_names = set(inspect.signature(Episode.consume_player).parameters)
    async_params = inspect.signature(Episode.aconsume_player).parameters
    assert {"prefer_languages", "prefer_players", "ban_players"} <= sync_names
    assert {"prefer_languages", "prefer_players", "ban_players"} <= set(async_params)
    # Keyword-only: inserting it positionally would silently turn an
    # existing positional ban_players list into preferred players.
    assert async_params["prefer_players"].kind is inspect.Parameter.KEYWORD_ONLY


async def test_aconsume_player_prefer_and_ban_match_sync():
    episode = make_episode(dict(OUTCOMES))
    sync_urls = list(
        episode.consume_player(
            ["VOSTFR"], prefer_players=["fast.test"], ban_players=["banned.test"]
        )
    )
    async_urls = [
        url
        async for url in episode.aconsume_player(
            ["VOSTFR"], prefer_players=["fast.test"], ban_players=["banned.test"]
        )
    ]
    assert async_urls == sync_urls == ["https://fast.test/12", "https://slow.test/11"]


async def test_aconsume_player_prefer_players_only():
    episode = make_episode(dict(OUTCOMES))
    urls = [
        url
        async for url in episode.aconsume_player(
            ["VOSTFR"], prefer_players=["banned.test", "fast.test"]
        )
    ]
    assert urls == [
        "https://banned.test/13",
        "https://fast.test/12",
        "https://slow.test/11",
    ]


async def test_aconsume_player_positional_ban_players_still_bans():
    episode = make_episode(dict(OUTCOMES))
    urls = [url async for url in episode.aconsume_player(["VOSTFR"], ["banned.test"])]
    assert urls == ["https://slow.test/11", "https://fast.test/12"]


async def test_aconsume_player_prefer_players_on_direct_urls():
    episode = Episode(
        Languages(
            {
                "vostfr": Players(
                    [
                        "https://slow.test/11",
                        "https://fast.test/12",
                        "https://banned.test/13",
                    ]
                )
            }
        ),
        _name="Episode 1",
    )
    sync_urls = list(
        episode.consume_player(
            ["VOSTFR"], prefer_players=["fast.test"], ban_players=["banned.test"]
        )
    )
    async_urls = [
        url
        async for url in episode.aconsume_player(
            ["VOSTFR"], prefer_players=["fast.test"], ban_players=["banned.test"]
        )
    ]
    assert async_urls == sync_urls
    assert async_urls[0] == "https://fast.test/12"
    assert "https://banned.test/13" not in async_urls


# --- Package-internal seams are not private ---


SHARED = {
    site_http: [
        "safe_url",
        "redact_urls",
        "host_key",
        "is_http_downgrade",
        "safe_netloc",
        "RedirectRefusedError",
    ],
    utils: ["bounded_int", "decoded_traversal", "atomic_write_bytes"],
    link_resolver: ["page_js_views", "bounded_field"],
    season: ["validated_page_url"],
}


def test_no_sibling_module_imports_an_underscore_name():
    root = Path(__file__).resolve().parents[1] / "anime_sama_api"
    offenders = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level > 0:
                offenders += [
                    f"{path.name}: {alias.name}"
                    for alias in node.names
                    if alias.name.startswith("_")
                ]
    assert offenders == []


def test_shared_helpers_dropped_the_underscore():
    for module, names in SHARED.items():
        for name in names:
            assert callable(getattr(module, name)), (module.__name__, name)
            assert not hasattr(module, f"_{name}"), (module.__name__, name)


def test_shared_helpers_are_not_public_api():
    for names in SHARED.values():
        for name in names:
            assert name not in anime_sama_api.__all__


# --- Global state and leaky seams ---


PACKAGE = Path(downloader_module.__file__).parents[1]


def test_no_module_level_progress_state():
    for name in (
        "download_progress",
        "total_progress",
        "progress",
        "_progress_ready",
        "_ensure_progress",
    ):
        assert name not in vars(downloader_module), name


def test_download_session_is_per_call_and_config_driven():
    session_type = downloader_module._DownloadSession
    plain = session_type(show_players=False)
    with_players = session_type(show_players=True)
    assert plain.downloads is not with_players.downloads
    assert plain.total is not with_players.total
    # show_players adds exactly the site column.
    assert len(with_players.downloads.columns) == len(plain.downloads.columns) + 1
    plain.downloads.add_task("x", episode_name="E", site="")
    assert with_players.downloads.tasks == []


def test_importing_downloader_reads_no_config_singleton():
    code = (
        "import sys; import anime_sama_api.cli.downloader; "
        "m = sys.modules['anime_sama_api.cli.config']; "
        "assert 'config' not in vars(m), 'config singleton loaded at import'"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_cli_is_a_regular_package():
    assert cli_package.__file__ is not None
    assert Path(cli_package.__file__).name == "__init__.py"


def test_package_imports_are_relative():
    offenders = []
    for path in PACKAGE.rglob("*.py"):
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            stripped = line.strip()
            if stripped.startswith(("from anime_sama_api", "import anime_sama_api")):
                offenders.append(f"{path.name}:{number}: {stripped}")
    assert offenders == []


def test_lazy_episode_delegates_without_cast():
    episode = Episode(
        Languages(vostfr=Players(["https://player.example/v"])),
        series_name="Series",
        season_name="Saison 1",
        _name="Episode 1",
    )

    async def resolve(players, reference):
        return reference

    lazy = LazyEpisode(episode, asyncio.new_event_loop(), resolve, threading.Event())
    assert lazy.name == episode.name
    assert lazy.series_name == episode.series_name
    assert lazy.season_name == episode.season_name
    assert lazy.languages is episode.languages
    source = Path(downloader_module.__file__).read_text(encoding="utf-8")
    assert "cast(list[Episode]" not in source
    assert "__getattr__" not in source


def test_players_resolver_is_read_only_without_assert():
    assert Players(["https://example.com/a"]).resolver is None
    for owner in (Players, DeferredPlayers):
        prop = inspect.getattr_static(owner, "resolver")
        assert isinstance(prop, property) and prop.fset is None
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404))
    )
    resolver = LinkResolver(client, "https://example.test/catalogue/x/saison1/vostfr/")
    try:
        deferred = DeferredPlayers(["lien:x"], resolver)
        assert deferred.resolver is resolver
    finally:
        asyncio.run(client.aclose())


def _fake_anime_sama(pages: int, fetched: list[int]) -> AnimeSama:
    class FakeAnimeSama(AnimeSama):
        async def _fetch_search_page(
            self, query: str, page: int | None = None
        ) -> httpx.Response:
            assert page is None
            fetched.append(1)
            return httpx.Response(200, text="page-1")

        async def _fetch_later_search_page(
            self, query: str, page: int
        ) -> httpx.Response:
            fetched.append(page)
            return httpx.Response(200, text=f"page-{page}")

        @staticmethod
        def _last_search_page(html: str) -> int:
            return pages

        def _yield_catalogues_from(self, html: str) -> Generator[Catalogue]:
            yield Catalogue(
                f"https://example.test/catalogue/{html}/",
                name=html,
                client=self.client,
            )

    return FakeAnimeSama("https://example.test/")


def test_search_and_search_iter_share_one_core():
    assert hasattr(AnimeSama, "_search_catalogues")
    fetched: list[int] = []
    anime = _fake_anime_sama(3, fetched)
    try:
        names = [catalogue.name for catalogue in asyncio.run(anime.search("q"))]
        assert names == ["page-1", "page-2", "page-3"]
        assert fetched == [1, 2, 3]

        fetched.clear()

        async def collect_first_then_rest():
            stream = anime.search_iter("q")
            first = await anext(stream)
            # Streaming: later pages are not fetched before consumption.
            assert fetched == [1]
            return [first, *[item async for item in stream]]

        names = [catalogue.name for catalogue in asyncio.run(collect_first_then_rest())]
        assert names == ["page-1", "page-2", "page-3"]
        assert fetched == [1, 2, 3]
    finally:
        asyncio.run(anime.aclose())


# --- Lean cuts keep behaviour, dead surface is gone ---


def test_dead_surface_removed():
    assert not hasattr(internal_player, "play_episode")
    assert not hasattr(internal_player, "PlayableEpisode")
    assert callable(internal_player.play_url)
    assert not hasattr(utils, "split_and_strip")
    assert not hasattr(utils, "filter_literal")
    assert utils.is_Literal is utils.is_literal
    fields = [f.name for f in dataclasses.fields(SeasonLangPage)]
    assert fields == ["lang_id", "html"]
    assert "pal" not in get_args(FlagId)
    assert set(flagid2lang) == set(get_args(FlagId))
    assert "crash" not in get_args(Reaction)
    assert "crash" not in how_to_react
    assert reaction_to("anything unknown") == ""
    assert not isinstance(LinkResolver.__dict__.get("data"), property)


async def test_catalogue_accessors_unchanged():
    page = (
        '<p id="synopsisText">Syn <b>opsis</b></p>'
        "<div>Actualit\u00e9 : <span>News line</span></div>"
        "<span><strong>Correspondance :</strong> ep 1</span>"
        '<dl class="oe-infos">'
        "<dt>Statut</dt><dd>En cours</dd>"
        "<dt>Diffusion</dt><dd>1999</dd>"
        "<dt>\u00c9pisodes</dt><dd>1180</dd>"
        "<dt>Chapitres</dt><dd>42</dd>"
        "<dt>Auteur</dt><dd>Eiichirou Oda</dd>"
        "<dt>Studio</dt><dd>Toei Animation</dd></dl>"
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=page))
    async with httpx.AsyncClient(transport=transport) as client:
        catalogue = Catalogue("https://example.test/catalogue/one/", client=client)
        assert await catalogue.state() == "En cours"
        assert await catalogue.year() == 1999
        assert await catalogue.episode_count() == 1180
        assert await catalogue.creator() == "Eiichirou Oda"
        assert await catalogue.studio() == "Toei Animation"
        assert await catalogue.news() == "News line"
        assert await catalogue.synopsis() == "Syn opsis"
        assert await catalogue.correspondence() == "ep 1"
        with pytest.warns(DeprecationWarning, match="chapter_count is deprecated"):
            assert await catalogue.chapter_count() == 42


# --- Lean cuts and standards, behaviour unchanged ---


ROOT = Path(__file__).resolve().parent.parent


def _source(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_lean_surface_removed():
    assert not hasattr(Season, "_get_players_from")
    catalogue = _source("anime_sama_api/catalogue.py")
    assert catalogue.count("seasons: skipping") == 1
    assert "must not be empty" not in _source("anime_sama_api/cli/config.py")
    assert "session.downloads.update(me, site=" not in _source(
        "anime_sama_api/cli/downloader.py"
    )


def test_standards_literals_and_imports():
    catalogue = _source("anime_sama_api/catalogue.py")
    assert "\\u00" not in catalogue
    assert "\\x27" not in catalogue
    assert "Actualité" in catalogue
    assert hasattr(downloader, "sha1")
    downloader_source = _source("anime_sama_api/cli/downloader.py")
    assert "    from hashlib import" not in downloader_source
    assert 'getattr(config, "show_players"' not in downloader_source


async def test_seasons_still_skip_non_relative_links(caplog):
    page = (
        '<script>panneauAnime("Saison 1", "saison1/vostfr");'
        'panneauAnime("Piege absolu", "https://evil.test/saison9/vostfr");'
        'panneauAnime("Piege chemin", "/catalogue/other/saison9/vostfr");'
        'panneauAnime("Piege parent", "../other/saison9/vostfr");'
        'panneauAnime("Piege js", "javascript:alert(1)/vostfr");'
        'panneauAnime("Saison 2", "saison2/vf");</script>'
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=page))
    async with httpx.AsyncClient(transport=transport) as client:
        catalogue = Catalogue(
            "https://example.test/catalogue/alpha/", name="Alpha", client=client
        )
        with caplog.at_level(logging.WARNING):
            seasons = await catalogue.seasons()
    assert [(season.name, season.url) for season in seasons] == [
        ("Saison 1", "https://example.test/catalogue/alpha/saison1/"),
        ("Saison 2", "https://example.test/catalogue/alpha/saison2/"),
    ]
    assert caplog.text.count("skipping") == 4


def test_empty_prefer_languages_still_rejected():
    with pytest.raises(config_module.ConfigError, match="prefer_languages"):
        config_module._normalize_languages([])
