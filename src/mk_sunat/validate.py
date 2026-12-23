"""Ask apiperu whether SUNAT has a document."""

import asyncio
import datetime
import json
from decimal import Decimal

import httpx
from pydantic import SecretStr

from mk_sunat._http import BearerAuth, header_count, is_compressed, read_capped
from mk_sunat.config import SunatConfig
from mk_sunat.errors import (
    AuthFailed,
    InvalidKey,
    ProviderUnavailable,
    QuotaExhausted,
    SourceChanged,
)
from mk_sunat.types import DocKey, Validation, ValidationState

URL = "https://api.apiperu.dev/cpe"
#: The answer is a few hundred bytes of JSON; anything near this is not it.
MAX_ANSWER_BYTES = 64 * 1024
# A total of this size is a mistake, and rounding a much larger one would fail.
_MAX_TOTAL = Decimal("1e12")
# ``comprobante_estado_codigo``. "0" is also what a document not yet reported gets.
_STATES: dict[str, ValidationState] = {"1": "accepted", "0": "not_found"}


async def validate_document(
    cfg: SunatConfig,
    key: DocKey,
    *,
    issue_date: datetime.date,
    total: Decimal,
    client: httpx.AsyncClient | None = None,
) -> Validation:
    """Ask whether SUNAT has this document with this date and total.

    It only answers: it downloads nothing, never retries and keeps no count of the quota.

    Args:
        cfg: Its ``apiperu_token`` is required; ``timeout_seconds`` bounds the whole call.
        key: The document. ``modo`` is not sent.
        issue_date: The date printed on the document.
        total: The total printed on it, sent with two decimals.
        client: Used when given, and left open. Its auth is not sent, but its default
            headers and cookies are, so give it none that hold credentials.

    Raises:
        AuthFailed: There is no token, or it was refused.
        InvalidKey: The total is not an amount, or apiperu refused the fields.
        QuotaExhausted: The account's calls ran out.
        ProviderUnavailable: apiperu could not be reached, answered too late or is down.
        SourceChanged: The answer is not the expected one.
    """
    token = cfg.apiperu_token
    if token is None:
        raise AuthFailed("no apiperu token")
    if not (total.is_finite() and 0 <= total < _MAX_TOTAL):
        raise InvalidKey("invalid total")
    fields: dict[str, str | float] = {
        "ruc_emisor": key.ruc_emisor,
        "codigo_tipo_documento": key.tipo,
        "serie_documento": key.serie,
        "numero_documento": str(key.numero),
        "fecha_de_emision": issue_date.isoformat(),
        "total": float(round(total, 2)),
    }
    if client is not None:
        body = await _ask(cfg, token, fields, client)
    else:
        async with httpx.AsyncClient() as owned:
            body = await _ask(cfg, token, fields, owned)
    return _parse(body)


async def _ask(
    cfg: SunatConfig,
    token: SecretStr,
    fields: dict[str, str | float],
    client: httpx.AsyncClient,
) -> bytes:
    try:
        async with asyncio.timeout(cfg.timeout_seconds):
            async with client.stream(
                "POST",
                URL,
                json=fields,
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
                timeout=cfg.timeout_seconds,
                follow_redirects=False,
                auth=BearerAuth(token),
            ) as response:
                return await _read(response)
    except TimeoutError:
        raise ProviderUnavailable("apiperu took too long") from None
    except httpx.HTTPError:
        raise ProviderUnavailable("apiperu could not be reached") from None


async def _read(response: httpx.Response) -> bytes:
    status = response.status_code
    if status == 400:
        raise InvalidKey("apiperu refused the document's fields")
    if status in (401, 403):
        raise AuthFailed("apiperu refused the token")
    if status == 429:
        raise QuotaExhausted("apiperu's quota ran out")
    if response.is_server_error:
        raise ProviderUnavailable(
            f"apiperu answered {status}",
            retry_after=header_count(response.headers.get("Retry-After", "")),
        )
    if status != 200 or is_compressed(response):
        raise SourceChanged(f"apiperu answered {status} without a readable result")
    body = await read_capped(response.aiter_bytes(), MAX_ANSWER_BYTES)
    if body is None:
        raise SourceChanged("apiperu's answer is too large")
    return body


def _parse(body: bytes) -> Validation:
    try:
        answer = json.loads(body)
    except (ValueError, RecursionError):
        raise SourceChanged("apiperu's answer is not JSON") from None
    if not isinstance(answer, dict) or answer.get("success") is not True:
        raise SourceChanged("apiperu did not report success")
    data = answer.get("data")
    codigo = data.get("comprobante_estado_codigo") if isinstance(data, dict) else None
    if not isinstance(codigo, str):
        raise SourceChanged("apiperu's answer has no state code")
    return Validation(estado=_STATES.get(codigo, "unknown"), codigo=codigo)
