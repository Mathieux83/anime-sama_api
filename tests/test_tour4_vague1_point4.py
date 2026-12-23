"""Tour 4 vague 1 point 4: the body cap bounds decompression memory.

``_read_capped`` used ``response.aiter_bytes()`` with no chunk size,
so httpx's decoder expanded a whole raw chunk before the cap was
checked: a 50 MiB gzip body (about 51 KiB on the wire) peaked far
above the 10 MiB cap even though the body is refused. The decoded
stream must be produced in bounded chunks and the cap checked
before a chunk is kept, so the peak stays near the cap whatever the
decompressed size. The bomb is served as a stream, like a network
response: ``content=`` would make httpx decode eagerly in the test
double itself, before the code under test runs.
"""

import gc
import gzip
import tracemalloc
import zlib

import httpx
import pytest

from anime_sama_api.site_http import SiteRequestError, get_with_retries

CAP_BYTES = 10 * 1024 * 1024
# Cap plus a wide margin for the current chunk and httpx/asyncio
# overhead: still far below the 50 MiB decompressed body, so a peak
# under this bound proves the decompression itself is bounded.
PEAK_BOUND_BYTES = 20 * 1024 * 1024


class OneChunkStream(httpx.AsyncByteStream):
    def __init__(self, content: bytes) -> None:
        self._content = content

    async def __aiter__(self):
        yield self._content


async def fetch(
    content: bytes, encoding: str | None, *, streamed: bool = False
) -> httpx.Response:
    headers = {} if encoding is None else {"Content-Encoding": encoding}

    def handler(request: httpx.Request) -> httpx.Response:
        if streamed:
            return httpx.Response(200, stream=OneChunkStream(content), headers=headers)
        return httpx.Response(200, content=content, headers=headers)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        return await get_with_retries(client, "https://example.test/page")


async def test_gzip_bomb_peak_memory_is_bounded_by_the_cap():
    bomb = gzip.compress(b"\0" * (50 * 1024 * 1024))
    # Warm up lazy allocations, then measure only the bomb fetch.
    await fetch(gzip.compress(b"warm up"), "gzip", streamed=True)
    gc.collect()
    if tracemalloc.is_tracing():
        tracemalloc.stop()
    tracemalloc.start()
    try:
        with pytest.raises(SiteRequestError, match="larger than"):
            await fetch(bomb, "gzip", streamed=True)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < PEAK_BOUND_BYTES, (
        f"peak {peak / 1024 / 1024:.1f} MiB for a 50 MiB gzip body "
        f"refused at the {CAP_BYTES // 1024 // 1024} MiB cap"
    )


@pytest.mark.parametrize(
    ("content", "encoding"),
    [
        (b"plain body", None),
        (b"plain body", "identity"),
        (gzip.compress(b"plain body"), "gzip"),
        (zlib.compress(b"plain body"), "deflate"),
        (gzip.compress(gzip.compress(b"plain body")), "gzip, gzip"),
    ],
)
@pytest.mark.parametrize("streamed", [False, True])
async def test_normal_body_is_unchanged(content, encoding, streamed):
    response = await fetch(content, encoding, streamed=streamed)
    assert response.content == b"plain body"
    assert "content-encoding" not in response.headers


async def test_raw_deflate_body_is_unchanged():
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    content = compressor.compress(b"plain body") + compressor.flush()
    response = await fetch(content, "deflate", streamed=True)
    assert response.content == b"plain body"


async def test_oversized_identity_body_is_still_refused():
    with pytest.raises(SiteRequestError, match="larger than"):
        await fetch(b"x" * (CAP_BYTES + 1), None, streamed=True)


async def test_corrupt_gzip_still_raises_site_request_error():
    with pytest.raises(SiteRequestError):
        await fetch(b"not gzip at all", "gzip", streamed=True)
