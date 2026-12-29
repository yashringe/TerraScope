"""A small HTTP client with the safety rules shared by all providers."""

import random
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from types import TracebackType
from typing import Self

import httpx

from terrascope.domain.errors import PermanentProviderError, TransientProviderError

MAX_EXPLANATION_BYTES = 300
_TRANSIENT_STATUS = frozenset({408, 429, 500, 502, 503, 504})


class HttpClient:
    """GET-only client with a host allow-list, a size limit and bounded retries.

    Use it as a context manager, so that open connections are closed.

    Args:
        allowed_hosts: The only hosts this client may contact. Redirects are not followed.
        max_bytes: Largest response body accepted.
        max_attempts: Total number of tries for transient failures.
        max_wait: Longest pause in seconds. A server asking for more is not waited for.
        client: Replaceable for tests.
        sleep: Replaceable for tests.
    """

    def __init__(
        self,
        allowed_hosts: frozenset[str],
        *,
        max_bytes: int = 50_000_000,
        max_attempts: int = 3,
        max_wait: float = 30.0,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self._allowed_hosts = allowed_hosts
        self._max_bytes = max_bytes
        self._max_attempts = max_attempts
        self._max_wait = max_wait
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(120.0, connect=10.0), headers={"User-Agent": "terrascope/0.1"}
        )
        self._sleep = sleep

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._client.close()

    def get(self, url: str) -> bytes:
        """Return the response body.

        Raises:
            TransientProviderError: If every attempt failed for a reason that may pass.
            PermanentProviderError: If repeating the request cannot help.
        """
        target = httpx.URL(url)
        if target.scheme != "https" or target.host not in self._allowed_hosts:
            raise PermanentProviderError(f"refusing to contact {target.scheme}://{target.host}")

        for attempt in range(1, self._max_attempts + 1):
            retry_after: float | None = None
            status: int | None = None
            explanation = ""
            try:
                with self._client.stream("GET", target, follow_redirects=False) as response:
                    if response.status_code == httpx.codes.OK:
                        return self._read_limited(response)
                    status = response.status_code
                    explanation = _read_explanation(response)
                    problem = f"HTTP {status} from {target}"
                    if explanation:
                        problem += f" ({explanation})"
                    if status not in _TRANSIENT_STATUS:
                        raise PermanentProviderError(problem)
                    retry_after = _parse_retry_after(response.headers.get("Retry-After"))
            except httpx.TransportError as error:
                problem = f"{type(error).__name__} while contacting {target}"

            if attempt == self._max_attempts:
                break
            wait = retry_after if retry_after is not None else _backoff(attempt)
            if wait > self._max_wait:
                raise TransientProviderError(
                    f"{problem}; asked to wait {wait:.0f} s",
                    wait,
                    status=status,
                    explanation=explanation,
                )
            self._sleep(wait)
        raise TransientProviderError(
            f"{problem} after {self._max_attempts} attempts",
            retry_after,
            status=status,
            explanation=explanation,
        )

    def _read_limited(self, response: httpx.Response) -> bytes:
        body = bytearray()
        for part in response.iter_bytes():
            body += part
            if len(body) > self._max_bytes:
                raise PermanentProviderError(f"response exceeds {self._max_bytes} bytes")
        return bytes(body)


def _read_explanation(response: httpx.Response) -> str:
    """Return the start of an error page as plain text."""
    start = next(response.iter_bytes(MAX_EXPLANATION_BYTES), b"")
    text = start[:MAX_EXPLANATION_BYTES].decode("utf-8", errors="replace")
    return "".join(character for character in text if character.isprintable())


def _backoff(attempt: int) -> float:
    """Exponential backoff with jitter, so that parallel workers do not retry in step."""
    return float(2 ** (attempt - 1)) * random.uniform(0.5, 1.5)  # noqa: S311


def _parse_retry_after(value: str | None) -> float | None:
    """Interpret a Retry-After header, which holds either seconds or an HTTP date."""
    if value is None:
        return None
    if value.strip().isdigit():
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - datetime.now(UTC)).total_seconds())
