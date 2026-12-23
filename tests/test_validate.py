"""Plan sunat validate: asking apiperu whether SUNAT has a document."""

import asyncio
import datetime
import json
import traceback
from collections.abc import Callable, Coroutine
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from mk_sunat import (
    AuthFailed,
    DocKey,
    InvalidKey,
    ProviderUnavailable,
    QuotaExhausted,
    SourceChanged,
    SunatConfig,
    SunatError,
    Validation,
    validate,
    validate_document,
)

TOKEN = "test-token"
KEY = DocKey(
    ruc_emisor="20000000001", tipo="01", serie="F001", numero=7, modo="recibido"
)
DAY = datetime.date(2026, 10, 29)

Handler = (
    Callable[[httpx.Request], httpx.Response]
    | Callable[[httpx.Request], Coroutine[Any, Any, httpx.Response]]
)


async def _ask(
    handler: Handler,
    total: Decimal = Decimal("112.80"),
    token: str | None = TOKEN,
    day: datetime.date = DAY,
    **config: float,
) -> Validation:
    secret = None if token is None else SecretStr(token)
    cfg = SunatConfig(apiperu_token=secret, **config)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await validate_document(
            cfg, KEY, issue_date=day, total=total, client=client
        )


def _state(codigo: object) -> Handler:
    answer = {"success": True, "data": {"comprobante_estado_codigo": codigo}}
    return lambda _request: httpx.Response(200, json=answer)


async def test_an_accepted_document_and_the_request_it_takes() -> None:
    """Plan step 1: code "1" is accepted; the request has the URL, headers and body."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _state("1")(request)

    result = await _ask(handler)

    assert (result.estado, result.codigo) == ("accepted", "1")
    (request,) = seen
    assert (request.method, str(request.url)) == ("POST", validate.URL)
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert request.headers["Accept"] == "application/json"
    assert json.loads(request.content) == {
        "ruc_emisor": "20000000001",
        "codigo_tipo_documento": "01",
        "serie_documento": "F001",
        "numero_documento": "7",
        "fecha_de_emision": "2026-10-29",
        "total": 112.8,
    }


@pytest.mark.parametrize(("codigo", "estado"), [("0", "not_found"), ("2", "unknown")])
async def test_other_state_codes(codigo: str, estado: str) -> None:
    """Plan step 1: "0" is not found, any other code is unknown and kept."""
    result = await _ask(_state(codigo))

    assert (result.estado, result.codigo) == (estado, codigo)


async def test_no_token_makes_no_request() -> None:
    """Plan step 1: without a token nothing is sent."""
    seen: list[httpx.Request] = []

    with pytest.raises(AuthFailed):
        await _ask(lambda r: seen.append(r) or httpx.Response(200), token=None)

    assert seen == []


@pytest.mark.parametrize(
    "token", ["", "tok\n", "tok\r\nX: y", "tok en", "tokñ", "tok\udcff"]
)
async def test_a_malformed_token_makes_no_request(token: str) -> None:
    """Review: a token that can't go in a header never reaches httpx, or its errors."""
    seen: list[httpx.Request] = []

    with pytest.raises(AuthFailed) as caught:
        await _ask(lambda r: seen.append(r) or httpx.Response(200), token=token)

    assert seen == []
    assert caught.value.__context__ is None


async def test_the_largest_total_is_sent() -> None:
    """Review: the limit refuses only what is at or above it."""
    result = await _ask(_state("1"), Decimal("999999999999.99"))

    assert result.estado == "accepted"


async def test_a_datetime_sends_only_its_date() -> None:
    """Review: a datetime is a date too, and its time is not sent."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _state("1")(request)

    await _ask(handler, day=datetime.datetime(2026, 1, 2, 3, 4))

    assert json.loads(seen[0].content)["fecha_de_emision"] == "2026-01-02"


async def test_without_a_client_one_is_made_and_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review: the call the README shows works and leaves no client open."""
    owned = httpx.AsyncClient(transport=httpx.MockTransport(_state("1")))
    monkeypatch.setattr(validate.httpx, "AsyncClient", lambda: owned)
    cfg = SunatConfig(apiperu_token=SecretStr(TOKEN))

    result = await validate_document(cfg, KEY, issue_date=DAY, total=Decimal(1))

    assert result.estado == "accepted"
    assert owned.is_closed


async def test_a_server_error_keeps_retry_after() -> None:
    """Review: the wait apiperu asks for reaches the caller."""
    with pytest.raises(ProviderUnavailable) as caught:
        await _ask(lambda _r: httpx.Response(503, headers={"Retry-After": "30"}))

    assert caught.value.retry_after == 30


@pytest.mark.parametrize("total", ["NaN", "Infinity", "-1", "1E+12", "1E+40", "1.005"])
async def test_a_total_that_is_not_an_amount_is_not_sent(total: str) -> None:
    """Plan step 1: a wrong total is a wrong field, refused before any request."""
    seen: list[httpx.Request] = []

    with pytest.raises(InvalidKey):
        await _ask(lambda r: seen.append(r) or httpx.Response(200), Decimal(total))

    assert seen == []


def _assert_keeps_no_token(error: SunatError) -> None:
    """No message, chained error or library frame holds the token or the request."""
    assert TOKEN not in str(error)
    assert error.__context__ is None
    frames = [
        frame.f_locals
        for frame, _ in traceback.walk_tb(error.__traceback__)
        if frame.f_globals["__name__"].startswith("mk_sunat")
    ]
    assert frames
    assert all("response" not in shown and TOKEN not in repr(shown) for shown in frames)


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, InvalidKey),
        (401, AuthFailed),
        (403, AuthFailed),
        (429, QuotaExhausted),
        (500, ProviderUnavailable),
        (503, ProviderUnavailable),
        (201, SourceChanged),
        (302, SourceChanged),
        (404, SourceChanged),
    ],
)
async def test_an_error_status(status: int, error: type[SunatError]) -> None:
    """Plan step 1: each status has its error, without the token or the body."""
    with pytest.raises(error) as caught:
        await _ask(lambda _r: httpx.Response(status, content=b"secret-body"))

    assert "secret-body" not in str(caught.value)
    _assert_keeps_no_token(caught.value)


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout])
async def test_a_failed_connection(failure: type[httpx.TransportError]) -> None:
    """Plan step 1: a connection error or timeout is the provider being unavailable."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise failure(f"Bearer {TOKEN}", request=request)

    with pytest.raises(ProviderUnavailable) as caught:
        await _ask(handler)

    _assert_keeps_no_token(caught.value)


async def test_the_deadline_covers_the_whole_call() -> None:
    """Plan step 1: cfg.timeout_seconds ends a call that hangs."""

    async def handler(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200)

    with pytest.raises(ProviderUnavailable, match="too long"):
        await _ask(handler, timeout_seconds=0.01)


@pytest.mark.parametrize(
    "body",
    [
        b'{"success": false, "data": {"comprobante_estado_codigo": "1"}}',
        b'{"success": true}',
        b'{"success": true, "data": []}',
        b'{"success": true, "data": {"comprobante_estado_codigo": 1}}',
        b'{"success": true, "data": {"comprobante_estado_codigo": ""}}',
        b'{"success": true, "data": {"comprobante_estado_codigo": "12345678901"}}',
        b'{"success": true, "data": {"comprobante_estado_codigo": "1\\n"}}',
        b'{"success": true, "data": {"comprobante_estado_codigo": "\\ud800"}}',
        b"[]",
        b"<html></html>",
        b"[" * 60_000,
        b" " * (validate.MAX_ANSWER_BYTES + 1),
    ],
    ids=[
        "refused",
        "no-data",
        "data-list",
        "number",
        "empty-code",
        "long-code",
        "newline-code",
        "surrogate-code",
        "list",
        "html",
        "deep",
        "big",
    ],
)
async def test_an_unexpected_answer(body: bytes) -> None:
    """Plan step 1: a 200 in an unknown shape or too large is SourceChanged."""
    with pytest.raises(SourceChanged):
        await _ask(lambda _r: httpx.Response(200, content=body))


async def test_a_compressed_answer_is_not_read() -> None:
    """Plan step 1: a body that would be decoded could pass the size cap."""
    with pytest.raises(SourceChanged):
        await _ask(lambda _r: httpx.Response(200, headers={"Content-Encoding": "br"}))


async def test_an_unexpected_exception_keeps_no_request() -> None:
    """Review: what passes through has no httpx frame left holding the token."""

    def handler(_request: httpx.Request) -> httpx.Response:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError) as caught:
        await _ask(handler)

    frames = [f.f_locals for f, _ in traceback.walk_tb(caught.value.__traceback__)]
    assert all("request" not in shown for shown in frames if "handler" not in shown)


class _BreakingBody(httpx.AsyncByteStream):
    """A body that fails after its first chunk."""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    async def __aiter__(self):
        yield b"{"
        raise self._error


@pytest.mark.parametrize("error", [RuntimeError("boom"), asyncio.CancelledError()])
async def test_a_failure_while_reading_keeps_no_response(error: BaseException) -> None:
    """Review: the response, and so the token, is in no library frame left behind."""
    with pytest.raises(type(error)) as caught:
        await _ask(lambda _r: httpx.Response(200, stream=_BreakingBody(error)))

    frames = [
        frame.f_locals
        for frame, _ in traceback.walk_tb(caught.value.__traceback__)
        if frame.f_globals["__name__"].startswith("mk_sunat")
    ]
    assert frames
    assert all("response" not in shown for shown in frames)
