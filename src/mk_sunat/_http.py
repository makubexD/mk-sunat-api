"""What the HTTP adapters share: bearer auth and guards on untrusted answers."""

import re
from collections.abc import AsyncIterable, Generator

import httpx
from pydantic import SecretStr

_HEADER_COUNT = re.compile(r"[0-9]{1,12}")
# Anything else can't go in a header, and the error about it would show the credential.
VISIBLE_ASCII = re.compile(r"[!-~]+")


class BearerAuth(httpx.Auth):
    """Sets the token on the request. As the request's auth, it replaces the client's own."""

    def __init__(self, token: SecretStr) -> None:
        self._token = token

    def auth_flow(
        self, request: httpx.Request
    ) -> Generator[httpx.Request, httpx.Response]:
        request.headers["Authorization"] = f"Bearer {self._token.get_secret_value()}"
        yield request


def is_compressed(response: httpx.Response) -> bool:
    """Whether the body would be decoded, and so could grow past a size cap."""
    encoding: str = response.headers.get("Content-Encoding", "identity")
    return encoding.lower() != "identity"


def header_count(value: str) -> int | None:
    """A header's non-negative whole number, or None."""
    return int(value) if _HEADER_COUNT.fullmatch(value) else None


async def read_capped(chunks: AsyncIterable[bytes], limit: int) -> bytes | None:
    """Return the body, or None when it is larger than the limit."""
    body = bytearray()
    async for chunk in chunks:
        body += chunk
        if len(body) > limit:
            return None
    return bytes(body)
