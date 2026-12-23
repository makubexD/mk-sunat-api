"""Plan sunat validate: asking apiperu whether SUNAT has a document."""

import asyncio
import datetime
import json
from collections.abc import Callable
from decimal import Decimal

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
    validate,
    validate_document,
)

TOKEN = "test-token"
KEY = DocKey(
    ruc_emisor="20000000001", tipo="01", serie="F001", numero=7, modo="recibido"
)
DAY = datetime.date(2026, 10, 29)

Handler = Callable[[httpx.Request], httpx.Response]


async def _ask(
    handler: Handler,
    total: Decimal = Decimal("112.80"),
    token: str | None = TOKEN,
    **config: float,
):
    secret = None if token is None else SecretStr(token)
    cfg = SunatConfig(apiperu_token=secret, **config)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await validate_document(
            cfg, KEY, issue_date=DAY, total=total, client=client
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


@pytest.mark.parametrize("total", ["NaN", "Infinity", "-1", "1E+40"])
async def test_a_total_that_is_not_an_amount_is_not_sent(total: str) -> None:
    """Plan step 1: a wrong total is a wrong field, refused before any request."""
    seen: list[httpx.Request] = []

    with pytest.raises(InvalidKey):
        await _ask(lambda r: seen.append(r) or httpx.Response(200), Decimal(total))

    assert seen == []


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

    assert TOKEN not in str(caught.value)
    assert "secret-body" not in str(caught.value)


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout])
async def test_a_failed_connection(failure: type[httpx.TransportError]) -> None:
    """Plan step 1: a connection error or timeout is the provider being unavailable."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise failure(f"Bearer {TOKEN}", request=request)

    with pytest.raises(ProviderUnavailable) as caught:
        await _ask(handler)

    assert TOKEN not in str(caught.value)
    assert caught.value.__suppress_context__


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
        b"[]",
        b"<html></html>",
        b"[" * 60_000,
        b" " * (validate.MAX_ANSWER_BYTES + 1),
    ],
    ids=["refused", "no-data", "data-list", "number", "list", "html", "deep", "big"],
)
async def test_an_unexpected_answer(body: bytes) -> None:
    """Plan step 1: a 200 in an unknown shape or too large is SourceChanged."""
    with pytest.raises(SourceChanged):
        await _ask(lambda _r: httpx.Response(200, content=body))


async def test_a_compressed_answer_is_not_read() -> None:
    """Plan step 1: a body that would be decoded could pass the size cap."""
    with pytest.raises(SourceChanged):
        await _ask(lambda _r: httpx.Response(200, headers={"Content-Encoding": "br"}))
