"""Tour 5 vague 3 point 11: final 5xx status_code + redirect docstring.

When retries are exhausted on a final 5xx response, the raised
``SiteRequestError`` named the status in its message but left
``status_code`` at ``None``, so programmatic callers could not tell a
503 from a transport failure. A transport failure with no response
keeps ``status_code is None``. The ``is_redirect_status`` docstring
also claimed to be wider than ``httpx.Response.is_redirect``; it is in
fact exactly that range (300-399), wider only than
``has_redirect_location`` (301/302/303/307/308 with a Location).
"""

import httpx
import pytest

from anime_sama_api.site_http import (
    SiteRequestError,
    error_for_response,
    get_with_retries,
    is_redirect_status,
)
from tests.helpers import make_sleep_recorder

URL = "https://example.test/page?token=query-secret"


@pytest.mark.asyncio
async def test_final_5xx_after_retries_keeps_last_status_code():
    delays, fake_sleep = make_sleep_recorder()
    statuses = iter([500, 502, 503])
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(next(statuses), text="server error")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError) as excinfo:
            await get_with_retries(client, URL, sleep=fake_sleep)

    assert excinfo.value.status_code == 503
    assert "503" in str(excinfo.value)
    assert "query-secret" not in str(excinfo.value)
    assert len(requests) == 3
    assert delays == [0.5, 1.0]


@pytest.mark.asyncio
async def test_single_attempt_5xx_keeps_status_code():
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        return httpx.Response(503, text="server error")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError) as excinfo:
            await get_with_retries(client, URL, attempts=1, sleep=fake_sleep)

    assert excinfo.value.status_code == 503


@pytest.mark.asyncio
async def test_transport_failure_without_response_keeps_none_status_code():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        raise httpx.ConnectError("connection refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError) as excinfo:
            await get_with_retries(client, URL, sleep=fake_sleep)

    assert excinfo.value.status_code is None
    assert len(requests) == 3


@pytest.mark.asyncio
async def test_5xx_then_transport_final_keeps_none_status_code():
    _delays, fake_sleep = make_sleep_recorder()
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(503, text="server error")
        raise httpx.ConnectError("connection refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SiteRequestError) as excinfo:
            await get_with_retries(client, URL, attempts=2, sleep=fake_sleep)

    # The final failure has no response: None stays legitimate there.
    assert excinfo.value.status_code is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [408, 429])
async def test_exhausted_retryable_4xx_is_returned_with_its_status(status):
    _delays, fake_sleep = make_sleep_recorder()

    def handler(request):
        return httpx.Response(status, headers={"Retry-After": "0"}, text="retry")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await get_with_retries(client, URL, sleep=fake_sleep)

    # No sibling defect: an exhausted 408/429 is returned to the
    # caller, and error_for_response already carries its status.
    assert response.status_code == status
    assert error_for_response(response).status_code == status


@pytest.mark.parametrize(
    "status,expected",
    [
        (299, False),
        (300, True),
        (301, True),
        (302, True),
        (303, True),
        (304, True),
        (305, True),
        (307, True),
        (308, True),
        (399, True),
        (400, False),
    ],
)
@pytest.mark.parametrize("with_location", [False, True])
def test_is_redirect_status_is_exactly_300_to_399(status, expected, with_location):
    headers = {"Location": "https://new.example.test/"} if with_location else {}
    response = httpx.Response(status, headers=headers)

    assert is_redirect_status(response) is expected
    # Same range as httpx's own is_redirect, Location or not.
    assert is_redirect_status(response) is response.is_redirect


def test_is_redirect_status_docstring_names_the_real_contract():
    doc = is_redirect_status.__doc__ or ""

    assert "300" in doc and "399" in doc
    assert "has_redirect_location" in doc
    assert "Wider than ``httpx.Response.is_redirect``" not in doc
