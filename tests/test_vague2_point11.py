"""Vague 2 point 11: catalogue metadata display and parsing.

``fancy_name`` embedded Rich markup (``[bright_black]``) that the CLI
selection printer escapes, so the tag showed literally; styling belongs
to the display layer. ``news()`` returned raw HTML entities, and
``is_mature()`` matched any yellow div followed anywhere later in the
page by "public averti", even outside the alert.
"""

from contextlib import asynccontextmanager
from io import StringIO

import httpx
import pytest
from rich.console import Console

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.cli import utils
from anime_sama_api.cli.utils import print_selection
from anime_sama_api.langs import flags

URL = "https://example.test/catalogue/alpha/"


@asynccontextmanager
async def _catalogue(page="", **kwargs):
    def handler(request):
        return httpx.Response(200, text=page)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        yield Catalogue(URL, client=client, **kwargs)


@pytest.mark.asyncio
async def test_fancy_name_is_plain_text(monkeypatch):
    async with (
        _catalogue(
            name="Alpha [2024]", alternative_names=["Alt"], languages={"VF"}
        ) as catalogue,
        _catalogue(name="Beta", languages={"VOSTFR"}) as beta,
    ):
        assert catalogue.fancy_name == f"Alpha [2024] - Alt {flags['VF']}"
        assert str(catalogue) == catalogue.fancy_name
        assert beta.fancy_name == "Beta"

        stream = StringIO()
        console = Console(
            file=stream, force_terminal=True, width=200, color_system="standard"
        )
        monkeypatch.setattr(utils, "print_func", console.print)
        print_selection([catalogue, beta])
        plain = utils.ANSI_ESCAPE.sub("", stream.getvalue())
        assert "Alpha [2024] - Alt" in plain
        assert "bright_black" not in plain
        assert "\x1b[" in stream.getvalue()  # display layer still styles


@pytest.mark.asyncio
async def test_news_decodes_html_entities():
    page = (
        "<div>Actualit\u00e9 : <span>"
        "Pr\u00e9vu &amp; confirm&#233; &#8212; caf&eacute;"
        "</span></div>"
    )
    async with _catalogue(page) as catalogue:
        assert await catalogue.news() == "Pr\u00e9vu & confirm\u00e9 \u2014 caf\u00e9"


@pytest.mark.parametrize(
    "page,expected",
    [
        ('<div class="alert yellow">Attention, public averti</div>', True),
        ('<div class="bg-yellow-100"><strong>public averti</strong></div>', True),
        ("<div id='a' class='x yellow y'>public averti</div>", True),
        ('<div class="yellow">Info</div><p>public averti</p>', False),
        ('<div class="yellow">' + "x" * 1100 + "public averti</div>", False),
        ('<div class="red">public averti</div>', False),
        ("<p>public averti</p>", False),
    ],
)
@pytest.mark.asyncio
async def test_is_mature_bounded_to_yellow_alert(page, expected):
    async with _catalogue(page) as catalogue:
        assert await catalogue.is_mature() is expected
