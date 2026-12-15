"""Read today's USD exchange rate from SUNAT's public file."""

import asyncio
import datetime
import re
from decimal import Decimal

import httpx

from mk_sunat._http import header_count, is_compressed, read_capped
from mk_sunat.config import SunatConfig
from mk_sunat.errors import NotFound, ProviderUnavailable, SourceChanged
from mk_sunat.types import ExchangeRate

#: What ``ExchangeRate.source`` holds. SUNAT's own home page reads this file.
SOURCE = "https://www.sunat.gob.pe/a/txt/tipoCambio.txt"
#: The file is one short line; anything larger is not it.
MAX_FILE_BYTES = 1024
# One line, ``dd/mm/yyyy|compra|venta|``.
_LINE = re.compile(
    r"([0-9]{2}/[0-9]{2}/[0-9]{4})\|([0-9]{1,3}\.[0-9]{1,6})\|([0-9]{1,3}\.[0-9]{1,6})\|"
)


async def exchange_rate(
    cfg: SunatConfig,
    day: datetime.date,
    *,
    client: httpx.AsyncClient | None = None,
) -> ExchangeRate:
    """Return SUNAT's rate for US dollars in soles, only when it is listed under ``day``.

    The file holds one date, today's, so no past date can be read.

    Args:
        cfg: Its ``timeout_seconds`` bounds the whole call.
        day: The date asked for, in Peru.
        client: Used when given, and left open. Its auth is not sent, but its default
            headers and cookies are, so give it none that hold credentials.

    Raises:
        NotFound: The file lists another date.
        ProviderUnavailable: SUNAT could not be reached, answered too late or is down.
        SourceChanged: The answer is not the expected file.
    """
    if client is not None:
        body = await _download(cfg, client)
    else:
        async with httpx.AsyncClient() as owned:
            body = await _download(cfg, owned)
    listed, compra, venta = _parse(body)
    if listed != day:
        raise NotFound("SUNAT lists no rate for that date")
    return ExchangeRate(
        date=day, published_for=listed, compra=compra, venta=venta, source=SOURCE
    )


async def _download(cfg: SunatConfig, client: httpx.AsyncClient) -> bytes:
    try:
        async with asyncio.timeout(cfg.timeout_seconds):
            async with client.stream(
                "GET",
                SOURCE,
                headers={"Accept-Encoding": "identity"},
                timeout=cfg.timeout_seconds,
                follow_redirects=False,
                # So the client's own credentials are not sent to SUNAT.
                auth=httpx.Auth(),
            ) as response:
                return await _read(response)
    except TimeoutError:
        raise ProviderUnavailable("SUNAT took too long") from None
    except httpx.HTTPError:
        raise ProviderUnavailable("SUNAT could not be reached") from None


async def _read(response: httpx.Response) -> bytes:
    if response.status_code == 429 or response.is_server_error:
        raise ProviderUnavailable(
            f"SUNAT answered {response.status_code}",
            retry_after=header_count(response.headers.get("Retry-After", "")),
        )
    if response.status_code != 200 or is_compressed(response):
        raise SourceChanged("SUNAT did not answer with the rate file")
    body = await read_capped(response.aiter_bytes(), MAX_FILE_BYTES)
    if body is None:
        raise SourceChanged("SUNAT's rate file is too large")
    return body


def _parse(body: bytes) -> tuple[datetime.date, Decimal, Decimal]:
    match = _LINE.fullmatch(body.decode("ascii", errors="replace").strip())
    if match is None:
        raise SourceChanged("SUNAT's rate file is not one rate line")
    try:
        listed = datetime.datetime.strptime(match[1], "%d/%m/%Y").date()
    except ValueError:
        raise SourceChanged("SUNAT's rate file has no real date") from None
    compra, venta = Decimal(match[2]), Decimal(match[3])
    # A buying rate above the selling one would mean the columns moved.
    if not 0 < compra <= venta:
        raise SourceChanged("SUNAT's rate file has implausible rates")
    return listed, compra, venta
