import ctypes
import re
import sys
from collections.abc import Callable
from ctypes import wintypes
from typing import Any, Protocol, TypeVar

from rich import print as print_func
from rich.markup import escape

input_func: Callable[..., str] = input
T = TypeVar("T")


class EmptySelectionError(Exception):
    """A selection was requested from an empty list of choices."""


class _SafeInput(Protocol):
    """Prompt-and-transform loop; ``install_clean_prompts`` swaps it."""

    def __call__(
        self,
        text: str,
        transform: Callable[[str], T],
        exceptions: tuple[type[Exception], ...] = ...,
    ) -> T: ...


def _safe_input(
    text: str,
    transform: Callable[[str], T],
    exceptions: tuple[type[Exception], ...] = (ValueError, IndexError),
) -> T:
    while True:
        try:
            print_func(text, end="")
            output = input_func()
            return transform(output)
        except exceptions:
            pass


safe_input: _SafeInput = _safe_input


def print_selection(choices: list[Any], print_choices: bool = True) -> None:
    if len(choices) == 0:
        raise EmptySelectionError("No result.")
    if len(choices) == 1:
        print_func(f"-> [blue]{escape(str(choices[0]))}")
        return
    if not print_choices:
        return
    for index, choice in enumerate(choices, start=1):
        line_colors = "yellow" if index % 2 == 0 else "white"
        print_func(
            f"[green][{index:{len(str(len(choices)))}}]",
            f"[{line_colors}]{escape(str(choice))}",
        )


def select_one(
    choices: list[T], msg: str = "Choose a number", **_: dict[Any, Any]
) -> T:
    print_selection(choices)
    if len(choices) == 1:
        return choices[0]

    def transform(string: str) -> T:
        index = int(string)
        if not 1 <= index <= len(choices):
            raise ValueError
        return choices[index - 1]

    return safe_input(f"[white]{msg}[/white]: \x1b[0;34m", transform)


def select_range(
    choices: list[T], msg: str = "Choose a range", print_choices: bool = True
) -> list[T]:
    print_selection(choices, print_choices)
    if len(choices) == 1:
        return [choices[0]]

    def transform(string: str) -> list[T]:
        if string in ("*", "all"):
            return choices
        ints_set: set[int] = set()
        for args in string.split(","):
            parts = args.split("-")
            if len(parts) == 1:
                single = parts[0].strip()
                if not single:
                    raise ValueError
                index = int(single)
                if not 1 <= index <= len(choices):
                    raise ValueError
                ints_set.add(index)
            elif len(parts) == 2:
                start = int(parts[0]) if parts[0].strip() else 1
                end = int(parts[1]) if parts[1].strip() else len(choices)
                if not 1 <= start <= end <= len(choices):
                    raise ValueError
                ints_set.update(range(start, end + 1))
            else:
                raise ValueError
        if not ints_set:
            raise ValueError
        return [choices[i - 1] for i in sorted(ints_set)]

    return safe_input(
        f"[white]{msg}[/white] [green][1-{len(choices)}][/]: \x1b[0;34m", transform
    )


ANSI_ESCAPE = re.compile("\\x1b\\[[0-?]*[ -/]*[@-~]")


def enable_terminal_colors() -> bool:
    """Enable ANSI sequences on Windows when possible."""
    stdout = getattr(sys, "stdout", None)
    if stdout is None or not stdout.isatty():
        return False
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except OSError:
        return False
    kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetConsoleMode.restype = wintypes.BOOL
    kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.SetConsoleMode.restype = wintypes.BOOL
    stdout_handle = kernel32.GetStdHandle(wintypes.DWORD(-11 & 4294967295))
    mode = wintypes.DWORD()
    if not kernel32.GetConsoleMode(stdout_handle, ctypes.byref(mode)):
        return False
    return bool(kernel32.SetConsoleMode(stdout_handle, mode.value | 4))


_blue_input_installed = False


def install_clean_prompts() -> None:
    global safe_input, input_func, _blue_input_installed
    if _blue_input_installed:
        return
    _blue_input_installed = True
    original_safe_input = safe_input
    original_input_func = input_func
    colors_enabled = enable_terminal_colors()

    def blue_input(*args: str, **kwargs: Any) -> str:
        if not colors_enabled:
            return original_input_func(*args, **kwargs)
        sys.stdout.write("\x1b[0;34m")
        sys.stdout.flush()
        try:
            return original_input_func(*args, **kwargs)
        finally:
            sys.stdout.write("\x1b[0m")
            sys.stdout.flush()

    def clean_safe_input(
        text: str,
        transform: Callable[[str], T],
        exceptions: tuple[type[Exception], ...] = (ValueError, IndexError),
    ) -> T:
        clean_text = ANSI_ESCAPE.sub("", text)
        return original_safe_input(clean_text, transform, exceptions)

    input_func = blue_input
    safe_input = clean_safe_input
