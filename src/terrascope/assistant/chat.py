"""Access to a language model through the chat interface that most providers and tools share.

It works with OpenAI and compatible services, and with models on the own computer, for example
in Ollama. The reply is untrusted: every use of it checks what it says.
"""

import json
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from terrascope.domain.errors import PermanentProviderError, TransientProviderError

MAX_ANSWER_TOKENS = 1500
MAX_BYTES = 1_000_000
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "host.docker.internal"})
"""Only here is a connection without encryption acceptable."""

_TRANSIENT = frozenset({408, 409, 429, 500, 502, 503, 504, 529})


@dataclass(frozen=True, slots=True)
class Reply:
    """What a model wrote, and what it cost."""

    text: str
    input_tokens: int
    output_tokens: int


class LanguageModel(Protocol):
    """One question to a model, with the shape of the answer."""

    @property
    def name(self) -> str:
        """Which model answers."""
        ...

    def complete(self, instructions: str, content: str, shape: dict[str, Any]) -> Reply:
        """Return a JSON text. It should have the shape, but that is not certain.

        Raises:
            TransientProviderError: If the same request may work later.
            PermanentProviderError: If the request can never work, for example with a wrong key.
        """
        ...


class ChatModel:
    """A model behind an OpenAI-compatible address. Close it after use.

    Args:
        url: Base address, such as ``https://api.openai.com/v1``.
        name: Name of the model at this address.
        key: Secret key, if the service needs one.
        temperature: 0 gives the steadiest answers. None leaves it to the service, because some
            models accept no other value.
        client: Replaceable for tests.
    """

    def __init__(
        self,
        url: str,
        name: str,
        key: str | None = None,
        *,
        temperature: float | None = 0.0,
        client: httpx.Client | None = None,
    ) -> None:
        address = httpx.URL(url)
        if address.scheme != "https" and address.host not in LOCAL_HOSTS:
            raise ValueError("the address of the model must start with https:// or be local")
        self._url = url.rstrip("/") + "/chat/completions"
        self._name = name
        self._key = key
        self._temperature = temperature
        # OpenAI has renamed the limit, and other services still use the old name.
        openai = address.host == "api.openai.com"
        self._limit = "max_completion_tokens" if openai else "max_tokens"
        # A model on the own computer can need minutes.
        self._client = client or httpx.Client(timeout=httpx.Timeout(300.0, connect=10.0))

    def close(self) -> None:
        """Close the connection."""
        self._client.close()

    @property
    def name(self) -> str:
        """Which model answers."""
        return self._name

    def complete(self, instructions: str, content: str, shape: dict[str, Any]) -> Reply:
        """Send one request."""
        body: dict[str, Any] = {
            "model": self._name,
            "messages": [
                {"role": "system", "content": instructions},
                {"role": "user", "content": content},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": True, "schema": shape},
            },
            self._limit: MAX_ANSWER_TOKENS,
        }
        if self._temperature is not None:
            body["temperature"] = self._temperature
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        return self._read(self._send(body, headers))

    def _send(self, body: dict[str, Any], headers: dict[str, str]) -> bytes:
        received = bytearray()
        try:
            with self._client.stream("POST", self._url, json=body, headers=headers) as response:
                status = response.status_code
                if status != httpx.codes.OK:
                    message = f"the language model service answered with HTTP {status}"
                    if status in _TRANSIENT:
                        raise TransientProviderError(message, status=status)
                    raise PermanentProviderError(message)
                for part in response.iter_bytes():
                    received += part
                    if len(received) > MAX_BYTES:
                        raise PermanentProviderError("the answer of the model is too large")
        except httpx.TransportError as error:
            # The text of the error can contain the address, which is no secret, but not the key.
            raise TransientProviderError(
                f"{type(error).__name__} while contacting the language model"
            ) from error
        return bytes(received)

    @staticmethod
    def _read(content: bytes) -> Reply:
        try:
            document = json.loads(content)
            text = document["choices"][0]["message"]["content"]
            usage = document.get("usage") or {}
            tokens = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
            raise PermanentProviderError(
                "the language model service sent an unknown format"
            ) from error
        # A refusal has no content. An empty text fails the next check like any other bad answer.
        return Reply(text if isinstance(text, str) else "", *tokens)
