"""Rescan point 8: only a missing [cli] extra may trigger the fallback.

``anime_sama_api/__init__.py`` imports the CLI downloader opportunistically.
Only ``rich`` / ``yt_dlp`` being absent (the [cli] extra) may install the
``CliExtraMissingError`` stubs; any other import failure is a real bug and
must propagate instead of being masked as "extra not installed".
"""

import importlib
import sys
import types
from pathlib import Path
from typing import cast

import pytest

import anime_sama_api


def _reload_blocking(monkeypatch: pytest.MonkeyPatch, blocked: str) -> None:
    # Drop the cached downloader so reloading the package really re-runs
    # ``from .cli.downloader import ...``; a None entry in sys.modules
    # makes importing ``blocked`` raise ModuleNotFoundError(name=blocked).
    monkeypatch.delitem(sys.modules, "anime_sama_api.cli.downloader", raising=False)
    monkeypatch.setitem(sys.modules, blocked, None)
    importlib.reload(anime_sama_api)


def _restore(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    importlib.reload(anime_sama_api)


@pytest.mark.parametrize("blocked", ["rich", "yt_dlp"])
def test_missing_cli_extra_dependency_installs_fallback(
    monkeypatch: pytest.MonkeyPatch, blocked: str
) -> None:
    try:
        _reload_blocking(monkeypatch, blocked)
        with pytest.raises(anime_sama_api.CliExtraMissingError):
            anime_sama_api.download(cast(anime_sama_api.Episode, object()), Path("."))
        assert anime_sama_api.main([]) == 1
    finally:
        _restore(monkeypatch)


def test_other_missing_module_is_reraised(monkeypatch: pytest.MonkeyPatch) -> None:
    # An internal module vanishing is a bug, not a missing [cli] extra:
    # it must surface with its own name instead of installing the stubs.
    try:
        with pytest.raises(ModuleNotFoundError) as excinfo:
            _reload_blocking(monkeypatch, "anime_sama_api.cli.config")
        assert excinfo.value.name == "anime_sama_api.cli.config"
    finally:
        _restore(monkeypatch)


def test_import_error_from_downloader_is_reraised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A downloader that exists but no longer provides the expected names
    # (e.g. a renamed function) raises ImportError, not ModuleNotFoundError:
    # that is a bug and must propagate too.
    broken = types.ModuleType("anime_sama_api.cli.downloader")
    monkeypatch.setitem(sys.modules, "anime_sama_api.cli.downloader", broken)
    try:
        with pytest.raises(ImportError, match="cannot import name 'download'"):
            importlib.reload(anime_sama_api)
    finally:
        _restore(monkeypatch)
