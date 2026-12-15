"""Phase 3: the exchange rate from SUNAT's public file."""

import asyncio
import datetime
from collections.abc import Callable
from decimal import Decimal

import httpx
import pytest

from mk_sunat import (
    NotFound,
    ProviderUnavailable,
    SourceChanged,
    SunatConfig,
    exchange,
    exchange_rate,
)

DAY = datetime.date(2026, 12, 14)
LINE = b"14/12/2026|3.466|3.471|\n"

Handler = Callable[[httpx.Request], httpx.Response]


async def _ask(handler: Handler, day: datetime.date = DAY, **config: float):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await exchange_rate(SunatConfig(**config), day, client=client)


def _answer(body: bytes = LINE, status: int = 200, **headers: str) -> Handler:
    return lambda _request: httpx.Response(status, content=body, headers=headers)


async def test_the_listed_day_gets_both_rates_as_published() -> None:
    """Phase 3: compra and venta are exact decimals, listed under the day asked."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=LINE)

    rate = await _ask(handler)

    assert (rate.compra, rate.venta) == (Decimal("3.466"), Decimal("3.471"))
    assert rate.date == rate.published_for == DAY
    assert rate.source == str(seen[0].url) == exchange.SOURCE


@pytest.mark.parametrize("offset", [-1, 1])
async def test_another_day_is_not_found(offset: int) -> None:
    """Phase 3: neither an older nor a newer rate answers for another day."""
    with pytest.raises(NotFound):
        await _ask(_answer(), DAY + datetime.timedelta(days=offset))


async def test_the_clients_credentials_are_not_sent() -> None:
    """Phase 3: a client with its own auth doesn't send it to SUNAT."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=LINE)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), auth=("user", "synthetic")
    ) as client:
        await exchange_rate(SunatConfig(), DAY, client=client)

    assert "Authorization" not in seen[0].headers


async def test_without_a_client_it_opens_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Phase 3: the caller need not pass a client."""
    real = httpx.AsyncClient
    monkeypatch.setattr(
        exchange.httpx,
        "AsyncClient",
        lambda: real(transport=httpx.MockTransport(_answer())),
    )

    assert (await exchange_rate(SunatConfig(), DAY)).venta == Decimal("3.471")


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"<html>Request Rejected</html>",
        b"14/12/2026|3.466|",
        b"14/12/2026|3.466|3.471|9|",
        b"14/12/2026|3,466|3,471|",
        b"31/02/2026|3.466|3.471|",
        b"14/12/2026|3.471|3.466|",
        b"14/12/2026|0.000|3.471|",
        b"14/12/2026|3.466|3.471|\n13/12/2026|3.460|3.470|",
        b"14/12/2026|3.466|3.471|" + b" " * 2000,
    ],
)
async def test_an_unexpected_file_is_source_changed(body: bytes) -> None:
    """Phase 3: never a guessed value from a file that isn't one plausible rate line."""
    with pytest.raises(SourceChanged):
        await _ask(_answer(body))


@pytest.mark.parametrize("status", [302, 403, 404])
async def test_an_unexpected_status_is_source_changed(status: int) -> None:
    """Phase 3: a moved or refused file is not a passing outage."""
    with pytest.raises(SourceChanged):
        await _ask(_answer(status=status, Location="https://example.com/"))


async def test_a_compressed_answer_is_source_changed() -> None:
    """Phase 3: a body that would grow when decoded is refused."""
    with pytest.raises(SourceChanged):
        await _ask(_answer(b"", **{"Content-Encoding": "gzip"}))


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_a_busy_or_failing_sunat_is_unavailable(status: int) -> None:
    """Phase 3: SUNAT down is retryable, with its Retry-After, and never billed."""
    with pytest.raises(ProviderUnavailable) as raised:
        await _ask(_answer(status=status, **{"Retry-After": "30"}))

    assert raised.value.retry_after == 30
    assert not raised.value.may_have_billed


async def test_a_connection_error_is_unavailable() -> None:
    """Phase 3: SUNAT unreachable."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    with pytest.raises(ProviderUnavailable):
        await _ask(handler)


async def test_a_slow_answer_is_unavailable() -> None:
    """Phase 3: the whole call ends within ``timeout_seconds``."""

    async def handler(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200, content=LINE)

    with pytest.raises(ProviderUnavailable):
        await _ask(handler, timeout_seconds=0.05)
