import pytest
from pytest import fixture

from anime_sama_api.cli import utils
from anime_sama_api.cli.utils import (
    EmptySelectionError,
    print_selection,
    select_one,
    select_range,
)


class InputMock:
    """Queued input double.

    ``assert_exhausted`` proves every queued answer was consumed, so a
    test cannot silently pass while the code asked fewer questions
    than the queue expected (or the queue held leftovers).
    """

    def __init__(self, input_queue: list[str]) -> None:
        self._queue = list(input_queue)

    def __call__(self) -> str:
        return self._queue.pop(0)

    def assert_exhausted(self) -> None:
        assert not self._queue, f"unused queued inputs: {self._queue}"


class PrintMock:
    """Expected-output double, compared letter by letter.

    ``assert_exhausted`` proves the full expected text was printed,
    so output shorter than expected cannot pass unnoticed.
    """

    def __init__(self, expected_console: str) -> None:
        self._expected = iter(expected_console)

    def __call__(self, *msgs: object, end: str = "\n", **_: object) -> None:
        msg = " ".join(map(str, msgs)) + end
        for letter in msg:
            assert letter == next(self._expected), msg

    def assert_exhausted(self) -> None:
        remaining = "".join(self._expected)
        assert not remaining, f"expected output not printed: {remaining!r}"


def input_mock(input_queue: list[str]) -> InputMock:
    return InputMock(input_queue)


def print_mock(expected_console: str) -> PrintMock:
    return PrintMock(expected_console)


@fixture
def choices():
    return ["abc", "def", 21, 5.2, {1, 2, 3}, "xyz"]


print_choices = "[green][1] [white]abc\n[green][2] [yellow]def\n[green][3] [white]21\n[green][4] [yellow]5.2\n[green][5] [white]{1, 2, 3}\n[green][6] [yellow]xyz\n"


def test_select_one(choices):
    inputs = input_mock(["abc", "1.2", "", "14", "2-4, 6, 1", "3"])
    utils.input_func = inputs
    output = print_mock(
        print_choices + "[white]Choose a number[/white]: \033[0;34m" * 6
    )
    utils.print_func = output  # ty: ignore[invalid-assignment]

    assert select_one(choices) == 21
    inputs.assert_exhausted()
    output.assert_exhausted()


def test_select_range(choices):
    inputs = input_mock(["abc", "1.2", "", "14", "1-4-5", "2-4, 6, 1"])
    utils.input_func = inputs
    output = print_mock(
        print_choices + "[white]Choose a range[/white] [green][1-6][/]: \033[0;34m" * 6
    )
    utils.print_func = output  # ty: ignore[invalid-assignment]

    assert select_range(choices) == ["abc", "def", 21, 5.2, "xyz"]
    inputs.assert_exhausted()
    output.assert_exhausted()


def test_select_one_reprompts_on_zero_and_negative(choices):
    # 0 and negatives are out of the displayed 1..n range: they must
    # re-prompt, not silently pick from the end of the list.
    inputs = input_mock(["0", "-1", "2"])
    utils.input_func = inputs
    output = print_mock(
        print_choices + "[white]Choose a number[/white]: \033[0;34m" * 3
    )
    utils.print_func = output  # ty: ignore[invalid-assignment]

    assert select_one(choices) == "def"
    inputs.assert_exhausted()
    output.assert_exhausted()


def test_select_range_reprompts_out_of_bounds_and_empty_then_sorts(choices):
    # 0, past-the-end and reversed (empty) ranges re-prompt instead of
    # wrapping to the last choice or returning an empty selection;
    # the accepted selection comes back in ascending order.
    inputs = input_mock(["0", "7", "0-2", "5-7", "5-3", "6, 1"])
    utils.input_func = inputs
    output = print_mock(
        print_choices + "[white]Choose a range[/white] [green][1-6][/]: \033[0;34m" * 6
    )
    utils.print_func = output  # ty: ignore[invalid-assignment]

    assert select_range(choices) == ["abc", "xyz"]
    inputs.assert_exhausted()
    output.assert_exhausted()


def test_select_range_all_choices(choices):
    inputs = input_mock(["*"])
    utils.input_func = inputs
    # "*" succeeds on the first attempt: the prompt is printed once.
    output = print_mock(
        print_choices + "[white]Choose a range[/white] [green][1-6][/]: \033[0;34m"
    )
    utils.print_func = output  # ty: ignore[invalid-assignment]

    assert select_range(choices) == choices
    inputs.assert_exhausted()
    output.assert_exhausted()


def test_auto_select():
    output = print_mock("-> [blue]1\n")
    utils.print_func = output  # ty: ignore[invalid-assignment]
    assert select_one([1]) == 1
    output.assert_exhausted()

    output = print_mock("-> [blue]1\n")
    utils.print_func = output  # ty: ignore[invalid-assignment]
    assert select_range([1]) == [1]
    output.assert_exhausted()

    # An empty selection raises instead of exiting the process; the
    # CLI entry point turns it into a message plus exit code 1.
    output = print_mock("")
    utils.print_func = output  # ty: ignore[invalid-assignment]
    with pytest.raises(EmptySelectionError, match="No result"):
        select_one([])

    output.assert_exhausted()


def test_select_range_empty_raises_instead_of_exiting():
    output = print_mock("")
    utils.print_func = output  # ty: ignore[invalid-assignment]
    with pytest.raises(EmptySelectionError, match="No result"):
        select_range([])

    output.assert_exhausted()


def test_print_selection(choices):
    output = print_mock("")
    utils.print_func = output  # ty: ignore[invalid-assignment]
    print_selection(choices, print_choices=False)
    output.assert_exhausted()

    output = print_mock("-> [blue]1\n")
    utils.print_func = output  # ty: ignore[invalid-assignment]
    print_selection([1], print_choices=False)
    output.assert_exhausted()

    output = print_mock("")
    utils.print_func = output  # ty: ignore[invalid-assignment]
    with pytest.raises(EmptySelectionError, match="No result"):
        print_selection([], print_choices=False)

    output.assert_exhausted()


def _render_print_selection(choices):
    # Real Rich rendering (not the print mock): markup errors and
    # swallowed site brackets only show up through an actual Console.
    from io import StringIO

    from rich.console import Console

    stream = StringIO()
    console = Console(
        file=stream, force_terminal=True, width=200, color_system="standard"
    )
    utils.print_func = console.print  # ty: ignore[invalid-assignment]
    print_selection(choices)
    return stream.getvalue()


def test_print_selection_escapes_site_markup():
    output = _render_print_selection(
        ["[/bold] Titre", "[red]Rouge[/red]", "Titre [VF] [2024] [] ["]
    )
    plain = utils.ANSI_ESCAPE.sub("", output)
    # Site names are shown verbatim, brackets included, without crashing.
    assert "[/bold] Titre" in plain
    assert "[red]Rouge[/red]" in plain
    assert "Titre [VF] [2024] [] [" in plain
    # Internal labels keep their Rich formatting (ANSI, no literal tags).
    assert "\x1b[" in output
    assert "[green]" not in plain
    assert "[white]" not in plain
    assert "[yellow]" not in plain


def test_print_selection_single_escapes_site_markup():
    output = _render_print_selection(["[red]Solo[/red]"])
    plain = utils.ANSI_ESCAPE.sub("", output)
    assert "-> [red]Solo[/red]" in plain
    assert "\x1b[" in output
    assert "[blue]" not in plain


def test_print_selection_normal_names_unchanged():
    output = _render_print_selection(["abc", "def"])
    plain = utils.ANSI_ESCAPE.sub("", output)
    assert plain == "[1] abc\n[2] def\n"
    assert "\x1b[" in output
