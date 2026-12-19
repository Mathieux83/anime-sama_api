import httpx
import pytest

from anime_sama_api.catalogue import Catalogue
from anime_sama_api.utils import (
    clean_html,
    remove_some_js_comments,
    split_and_strip,
    zip_varlen,
)


def test_zip_varlen():
    data = [(11, 12, 13), (21, 22, 23, 24), (31, 32), (41, 42, 43, 44)]
    expected = [[11, 21, 31, 41], [12, 22, 32, 42], [13, 23, 43], [24, 44]]
    assert zip_varlen(*data) == expected


def test_split_and_strip():
    data = "some\t \ngood\r\f\v\ntext"
    assert split_and_strip(data, (" ", "\r")) == ["some", "good", "text"]


def test_remove_some_js_comments():
    # assert remove_some_js_comments("<p>Hello</p> // end of line\nNew"), "<p>Hello</p> \nNew"
    assert remove_some_js_comments("<p>Hello</p> /* end of line\nNew */"), (
        "<p>Hello</p>"
    )
    assert remove_some_js_comments("<!-- <p>Hello</p> -->\nNew"), "\nNew"


def test_clean_html_strips_tags_and_entities():
    assert clean_html("<b>One</b> &amp;  Two") == "One & Two"
    assert clean_html("  plain\n text ") == "plain text"


async def test_chapter_count_warns_deprecated():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200, text='<dl class="oe-infos"><dt>Chapitres</dt><dd>42</dd></dl>'
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        catalogue = Catalogue("https://example.test/catalogue/one/", client=client)
        with pytest.warns(DeprecationWarning, match="chapter_count is deprecated"):
            assert await catalogue.chapter_count() == 42

    # Served through the transport seam: exactly one page GET.
    assert len(requests) == 1
