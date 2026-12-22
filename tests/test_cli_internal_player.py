"""open_silent_process: the player must not block on a full pipe.

On Linux/macOS the child's stdout was a PIPE nobody ever reads, so a
chatty player deadlocks once the pipe buffer fills. Both streams go
to DEVNULL there; Windows keeps inheriting the console.
"""

import subprocess

import pytest

from anime_sama_api.cli import internal_player


def capture_popen(monkeypatch: pytest.MonkeyPatch, os_name: str) -> dict:
    captured: dict = {}

    def fake_popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return "process"

    monkeypatch.setattr(internal_player.os, "name", os_name)
    monkeypatch.setattr(internal_player.subprocess, "Popen", fake_popen)
    return captured


def test_open_silent_process_posix_discards_stdout_and_stderr(
    monkeypatch: pytest.MonkeyPatch,
):
    captured = capture_popen(monkeypatch, "posix")

    assert internal_player.open_silent_process(["mpv", "url"]) == "process"
    assert captured["command"] == ["mpv", "url"]
    assert captured["kwargs"] == {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }


def test_open_silent_process_windows_inherits_console(
    monkeypatch: pytest.MonkeyPatch,
):
    captured = capture_popen(monkeypatch, "nt")

    assert internal_player.open_silent_process(["mpv", "url"]) == "process"
    assert captured["kwargs"] == {}
