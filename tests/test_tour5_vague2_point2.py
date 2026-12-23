"""Tour 5 vague 2 point 2: truncated/trailing/multi-member bodies.

The bounded gzip/deflate decoder in ``site_http`` never checked
``decompressor.eof`` or ``unused_data``: a truncated gzip/deflate
body was returned as if whole, a second gzip member (or any
trailing bytes) was silently dropped, and a ``Content-Encoding``
header naming 2000 layers recursed once per layer and died with
``RecursionError``. Bodies are served as streams, like network
responses: ``content=`` would make httpx decode eagerly in the
test double itself, before the code under test runs.
"""

import gzip
import zlib

import httpx
import pytest

from anime_sama_api.site_http import SiteRequestError, get_with_retries


class PiecesStream(httpx.AsyncByteStream):
    def __init__(self, pieces: list[bytes]) -> None:
        self._pieces = pieces

    async def __aiter__(self):
        for piece in self._pieces:
            yield piece


async def fetch(pieces: bytes | list[bytes], encoding: str) -> httpx.Response:
    if isinstance(pieces, bytes):
        pieces = [pieces]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=PiecesStream(pieces),
            headers={"Content-Encoding": encoding},
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        return await get_with_retries(client, "https://example.test/page")


def raw_deflate(body: bytes) -> bytes:
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return compressor.compress(body) + compressor.flush()


@pytest.mark.parametrize(
    ("content", "encoding"),
    [
        (gzip.compress(b"plain body")[:-8], "gzip"),
        (gzip.compress(b"plain body" * 100)[:20], "gzip"),
        (zlib.compress(b"plain body")[:-4], "deflate"),
        (raw_deflate(b"plain body")[:-2], "deflate"),
        (b"", "gzip"),
        (b"", "deflate"),
    ],
)
async def test_truncated_body_is_refused(content, encoding):
    with pytest.raises(SiteRequestError, match="truncated"):
        await fetch(content, encoding)


async def test_truncated_second_gzip_member_is_refused():
    content = gzip.compress(b"first ") + gzip.compress(b"second")[:5]
    with pytest.raises(SiteRequestError, match="truncated"):
        await fetch(content, "gzip")


async def test_multi_member_gzip_is_decoded_whole():
    content = gzip.compress(b"first ") + gzip.compress(b"second")
    response = await fetch(content, "gzip")
    assert response.content == b"first second"


async def test_multi_member_gzip_split_across_chunks():
    first = gzip.compress(b"first ")
    second = gzip.compress(b"second")
    pieces = [first, second[:5], second[5:]]
    response = await fetch(pieces, "gzip")
    assert response.content == b"first second"


async def test_multi_member_gzip_at_exact_chunk_boundary():
    # First member expands to exactly two read chunks: the decoder
    # reaches eof with a full output piece and the next member in
    # unused_data, which must be chained, not re-fed to the ended
    # decompressor.
    content = gzip.compress(b"A" * (2 * 65536)) + gzip.compress(b"B")
    response = await fetch(content, "gzip")
    assert response.content == b"A" * (2 * 65536) + b"B"


@pytest.mark.parametrize(
    ("pieces", "encoding"),
    [
        (gzip.compress(b"plain body") + b"GARBAGE!", "gzip"),
        ([gzip.compress(b"plain body"), b"GARBAGE!"], "gzip"),
        (zlib.compress(b"plain body") + b"GARBAGE!", "deflate"),
        ([zlib.compress(b"plain body"), b"GARBAGE!"], "deflate"),
        (raw_deflate(b"plain body") + b"GARBAGE!", "deflate"),
    ],
)
async def test_trailing_bytes_after_stream_end_are_refused(pieces, encoding):
    with pytest.raises(SiteRequestError):
        await fetch(pieces, encoding)


async def test_2000_encoding_layers_are_refused_not_recursed():
    encoding = ", ".join(["gzip"] * 2000)
    with pytest.raises(SiteRequestError, match="layers"):
        await fetch(gzip.compress(b"plain body"), encoding)


async def test_five_encoding_layers_still_decode():
    content = b"plain body"
    for _ in range(5):
        content = gzip.compress(content)
    response = await fetch(content, ", ".join(["gzip"] * 5))
    assert response.content == b"plain body"


async def test_multi_member_gzip_still_counts_toward_the_cap():
    member = gzip.compress(b"\0" * (6 * 1024 * 1024))
    with pytest.raises(SiteRequestError, match="larger than"):
        await fetch(member + member, "gzip")
