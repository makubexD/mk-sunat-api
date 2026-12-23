"""Ask apiperu whether SUNAT has a document.

A failure is returned up to ``validate_document`` and raised there, so no error keeps the
request, and with it the token.
"""

import asyncio
import datetime
import json
import re
import traceback
from decimal import Decimal

import httpx
from pydantic import SecretStr

from mk_sunat._http import (
    VISIBLE_ASCII,
    BearerAuth,
    header_count,
    is_compressed,
    read_capped,
)
from mk_sunat.config import SunatConfig
from mk_sunat.errors import (
    AuthFailed,
    InvalidKey,
    ProviderUnavailable,
    QuotaExhausted,
    SourceChanged,
    SunatError,
)
from mk_sunat.types import DocKey, Validation, ValidationState

URL = "https://api.apiperu.dev/cpe"
#: The answer is a few hundred bytes of JSON; anything near this is not it.
MAX_ANSWER_BYTES = 64 * 1024
# A total of this size is a mistake, and rounding a much larger one would fail.
_MAX_TOTAL = Decimal("1e12")
# It is returned to the caller, so it must be safe to log and store.
_CODE = re.compile(r"[0-9A-Za-z]{1,10}")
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
        total: The total printed on it, with at most two decimals.
        client: Used when given, and left open. Its auth is not sent, but its default
            headers and cookies are, so give it none that hold credentials.

    Raises:
        AuthFailed: The token is missing, malformed or refused.
        InvalidKey: The total is not an amount, or apiperu refused the fields.
        QuotaExhausted: The account's calls ran out.
        ProviderUnavailable: apiperu could not be reached, answered too late or is down.
        SourceChanged: The answer is not the expected one.
    """
    token = cfg.apiperu_token
    if token is None or not VISIBLE_ASCII.fullmatch(token.get_secret_value()):
        raise AuthFailed("the apiperu token is missing or malformed")
    if not (total.is_finite() and 0 <= total < _MAX_TOTAL and total == round(total, 2)):
        raise InvalidKey("invalid total")
    fields: dict[str, str | float] = {
        "ruc_emisor": key.ruc_emisor,
        "codigo_tipo_documento": key.tipo,
        "serie_documento": key.serie,
        "numero_documento": str(key.numero),
        # Not isoformat(): a datetime, which is a date too, would add its time.
        "fecha_de_emision": f"{issue_date:%Y-%m-%d}",
        "total": float(total),
    }
    if client is not None:
        answer = await _ask(cfg, token, fields, client)
    else:
        async with httpx.AsyncClient() as owned:
            answer = await _ask(cfg, token, fields, owned)
    if isinstance(answer, SunatError):
        raise answer
    return _parse(answer)


async def _ask(
    cfg: SunatConfig,
    token: SecretStr,
    fields: dict[str, str | float],
    client: httpx.AsyncClient,
) -> bytes | SunatError:
    """Send the request. A failure is returned, not raised."""
    try:
        async with asyncio.timeout(cfg.timeout_seconds):
            return await _exchange(cfg, token, fields, client)
    except TimeoutError:
        return ProviderUnavailable("apiperu took too long")
    except httpx.HTTPError:
        return ProviderUnavailable("apiperu could not be reached")
    except BaseException as error:
        # A cancellation or a closed client passes through, but httpx's finished
        # frames hold the request and its token.
        traceback.clear_frames(error.__traceback__)
        raise


async def _exchange(
    cfg: SunatConfig,
    token: SecretStr,
    fields: dict[str, str | float],
    client: httpx.AsyncClient,
) -> bytes | SunatError:
    # Its own function, so the frame holding the response has ended and can be cleared.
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


async def _read(response: httpx.Response) -> bytes | SunatError:
    status = response.status_code
    if status == 400:
        return InvalidKey("apiperu refused the document's fields")
    if status in (401, 403):
        return AuthFailed("apiperu refused the token")
    if status == 429:
        return QuotaExhausted("apiperu's quota ran out")
    if response.is_server_error:
        return ProviderUnavailable(
            f"apiperu answered {status}",
            retry_after=header_count(response.headers.get("Retry-After", "")),
        )
    if status != 200 or is_compressed(response):
        return SourceChanged(f"apiperu answered {status} without a readable result")
    body = await read_capped(response.aiter_bytes(), MAX_ANSWER_BYTES)
    if body is None:
        return SourceChanged("apiperu's answer is too large")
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
    if not isinstance(codigo, str) or not _CODE.fullmatch(codigo):
        raise SourceChanged("apiperu's answer has no state code")
    return Validation(estado=_STATES.get(codigo, "unknown"), codigo=codigo)
