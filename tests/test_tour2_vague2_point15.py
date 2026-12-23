"""Tour 2 finding 15: targeted branches the coverage floor could not see.

Vostfr flag mapping (season), clean prompts / terminal colors
(cli.utils), transfer-page crossing and provider-chain guards
(top_level), and the generic-exception retry (link_resolver).
Behaviour is asserted through the public seams (Season.episodes,
find_site_url, LinkResolver.resolve, install_clean_prompts), not by
calling the private helpers, except enable_terminal_colors which is
the unit under test.
"""

import ctypes
import io
import json
import sys
from collections.abc import Callable
from types import SimpleNamespace

import httpx
import pytest

from anime_sama_api.cli import utils
from anime_sama_api.link_resolver import LinkError, LinkResolver, parse_page
from anime_sama_api.season import Season
from anime_sama_api.top_level import find_site_url
from tests.helpers import make_sleep_recorder

pytest_plugins = ("pytest_asyncio",)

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
    assert utils.enable_terminal_colors() is False


def test_enable_terminal_colors_without_stdout(monkeypatch):
    # pythonw / detached processes have no stdout: colors are simply
    # impossible, not a crash (the docstring says "when possible").
    monkeypatch.setattr(sys, "stdout", None)
    assert utils.enable_terminal_colors() is False


def test_enable_terminal_colors_posix_tty(monkeypatch):
    monkeypatch.setattr(sys, "stdout", _FakeStdout(tty=True))
    monkeypatch.setattr(sys, "platform", "linux")
    assert utils.enable_terminal_colors() is True


def test_enable_terminal_colors_windows_sets_vt_mode(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(sys, "stdout", _FakeStdout(tty=True))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        utils.ctypes,
        "WinDLL",
        lambda name, use_last_error: _fake_kernel32(calls=calls),
        raising=False,
    )
    assert utils.enable_terminal_colors() is True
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
        utils.ctypes,
        "WinDLL",
        lambda name, use_last_error: _fake_kernel32(
            get_mode=get_mode, set_mode=set_mode
        ),
        raising=False,
    )
    assert utils.enable_terminal_colors() is False


def test_enable_terminal_colors_windows_dll_unavailable(monkeypatch):
    def no_dll(name, use_last_error):
        raise OSError("kernel32 unavailable")

    monkeypatch.setattr(sys, "stdout", _FakeStdout(tty=True))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(utils.ctypes, "WinDLL", no_dll, raising=False)
    assert utils.enable_terminal_colors() is False


# --- cli.utils: install_clean_prompts -----------------------------------


def _install_prompts(monkeypatch, answers, *, colors: bool):
    printed: list[str] = []
    queue = list(answers)

    def fake_input(*args: str, **kwargs: object) -> str:
        outcome = queue.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(utils, "_blue_input_installed", False)
    monkeypatch.setattr(utils, "safe_input", utils._safe_input)
    monkeypatch.setattr(utils, "input_func", fake_input)
    monkeypatch.setattr(
        utils, "print_func", lambda text, end="\n": printed.append(text + end)
    )
    monkeypatch.setattr(utils, "enable_terminal_colors", lambda: colors)
    stdout = _FakeStdout(tty=True)
    monkeypatch.setattr(sys, "stdout", stdout)
    utils.install_clean_prompts()
    return printed, stdout, queue


def test_install_clean_prompts_strips_ansi_and_colors_input(monkeypatch):
    printed, stdout, queue = _install_prompts(monkeypatch, ["42"], colors=True)
    result = utils.safe_input("\x1b[0;34mChoose\x1b[0m: ", int)
    assert result == 42
    assert printed == ["Choose: "]
    assert stdout.getvalue() == "\x1b[0;34m\x1b[0m"
    assert queue == []


def test_install_clean_prompts_is_idempotent(monkeypatch):
    _printed, stdout, _queue = _install_prompts(monkeypatch, ["x"], colors=True)
    safe_input, input_func = utils.safe_input, utils.input_func
    utils.install_clean_prompts()
    assert utils.safe_input is safe_input
    assert utils.input_func is input_func
    # One blue wrapper only: a second install must not stack escapes.
    assert utils.input_func() == "x"
    assert stdout.getvalue() == "\x1b[0;34m\x1b[0m"


def test_install_clean_prompts_without_colors_writes_no_ansi(monkeypatch):
    printed, stdout, _queue = _install_prompts(monkeypatch, ["7"], colors=False)
    assert utils.safe_input("\x1b[31mN\x1b[0m: ", int) == 7
    assert printed == ["N: "]
    assert stdout.getvalue() == ""


def test_install_clean_prompts_resets_color_when_input_raises(monkeypatch):
    _printed, stdout, _queue = _install_prompts(monkeypatch, [EOFError()], colors=True)
    with pytest.raises(EOFError):
        utils.input_func()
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
