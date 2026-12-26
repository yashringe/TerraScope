from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from terrascope.domain.errors import PermanentProviderError, TransientProviderError
from terrascope.providers.http import HttpClient

URL = "https://data.example/file"
Reply = httpx.Response | Exception


def make_client(
    replies: list[Reply], *, max_bytes: int = 1000
) -> tuple[HttpClient, list[float], Callable[[], int]]:
    """Client that serves the replies in order, with recorded waits and a request counter."""
    waits: list[float] = []
    served = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal served
        reply = replies[served]
        served += 1
        if isinstance(reply, Exception):
            raise reply
        return reply

    client = HttpClient(
        frozenset({"data.example"}),
        max_bytes=max_bytes,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=waits.append,
    )
    return client, waits, lambda: served


def test_retries_transient_failures_with_growing_waits() -> None:
    client, waits, count = make_client(
        [httpx.Response(503), httpx.ConnectTimeout("slow"), httpx.Response(200, content=b"ok")]
    )
    assert client.get(URL) == b"ok"
    assert count() == 3
    assert 0.5 <= waits[0] <= 1.5
    assert 1.0 <= waits[1] <= 3.0


def test_gives_up_after_the_last_attempt() -> None:
    client, waits, count = make_client([httpx.Response(500)] * 3)
    with pytest.raises(TransientProviderError, match="after 3 attempts"):
        client.get(URL)
    assert (count(), len(waits)) == (3, 2)


@pytest.mark.parametrize("status", [301, 400, 404])
def test_permanent_failures_are_not_retried(status: int) -> None:
    client, _, count = make_client([httpx.Response(status, headers={"Location": "https://x.test"})])
    with pytest.raises(PermanentProviderError, match=str(status)):
        client.get(URL)
    assert count() == 1


def test_retry_after_seconds_is_respected() -> None:
    client, waits, _ = make_client(
        [httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200)]
    )
    client.get(URL)
    assert waits == [7.0]


def test_long_retry_after_is_left_to_the_scheduler() -> None:
    tomorrow = format_datetime(datetime.now(UTC) + timedelta(days=1), usegmt=True)
    client, waits, count = make_client([httpx.Response(429, headers={"Retry-After": tomorrow})])
    with pytest.raises(TransientProviderError, match="asked to wait"):
        client.get(URL)
    assert (count(), waits) == (1, [])


def test_unreadable_retry_after_falls_back_to_backoff() -> None:
    client, waits, _ = make_client(
        [httpx.Response(429, headers={"Retry-After": "soon"}), httpx.Response(200)]
    )
    client.get(URL)
    assert 0.5 <= waits[0] <= 1.5


@pytest.mark.parametrize(
    "url", ["http://data.example/x", "https://other.example/x", "https://169.254.169.254/x"]
)
def test_other_hosts_and_plain_http_are_refused(url: str) -> None:
    client, _, count = make_client([])
    with pytest.raises(PermanentProviderError, match="refusing"):
        client.get(url)
    assert count() == 0


def test_size_limit() -> None:
    client, _, _ = make_client([httpx.Response(200, content=b"x" * 11)], max_bytes=10)
    with pytest.raises(PermanentProviderError, match="exceeds"):
        client.get(URL)


def test_at_least_one_attempt() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        HttpClient(frozenset(), max_attempts=0)
