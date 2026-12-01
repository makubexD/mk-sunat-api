"""Perunio's document download API. Everything it returns is untrusted."""

import hashlib
import re

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from mk_sunat.errors import (
    AuthFailed,
    InvalidKey,
    NotFound,
    ProviderUnavailable,
    QuotaExhausted,
    SourceChanged,
    SunatError,
)
from mk_sunat.types import DocFile, DocKey, FileKind

BASE_URL = "https://api.perunio.pe/v1/comprobantes"
MAX_FILE_BYTES = 10 * 1024 * 1024
CREDITS_HEADER = "X-Perunio-Descargas-Restantes"
_TIPO_GUIA = "09"
_REGISTROS = {"recibido": "rce", "emitido": "rvie"}
_UTF8_BOM = b"\xef\xbb\xbf"
_ZIP_MAGIC = b"PK"
_SIGNATURES: dict[FileKind, tuple[bytes, ...]] = {
    FileKind.pdf: (b"%PDF-",),
    FileKind.xml: (b"<",),
    FileKind.cdr: (b"<", _ZIP_MAGIC),
}
_DISPOSITION_NAME = re.compile(
    r'(?:^|;)\s*filename\s*=\s*(?:"([^"]*)"|([^;]*))', re.IGNORECASE
)
_SAFE_NAME = re.compile(r"(?!\.)[A-Za-z0-9._-]{1,120}")
_HEADER_COUNT = re.compile(r"[0-9]{1,12}")
MAX_ERROR_BYTES = 64 * 1024
_ERROR_CODE = re.compile(r"[A-Z_]{1,60}")
# Statuses and codes that mean one thing. Anything else is handled in _error_for.
_ERRORS_BY_CODE: dict[tuple[int, str], type[SunatError]] = {
    (400, "SOLICITUD_INVALIDA"): InvalidKey,
    (400, "NO_DESCARGABLE"): InvalidKey,
    (403, "CUOTA_AGOTADA"): QuotaExhausted,
    (404, "COMPROBANTE_NO_ENCONTRADO"): NotFound,
    (422, "SUNAT_CREDENCIALES_RECHAZADAS"): AuthFailed,
    (422, "SOL_DOBLE_FACTOR"): AuthFailed,
}
# Errors raised before the request leaves, so nothing can have been charged.
_NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class _ErrorDetail(BaseModel):
    codigo: str


class _ErrorBody(BaseModel):
    error: _ErrorDetail


async def download_file(
    client: httpx.AsyncClient, api_key: SecretStr, key: DocKey, kind: FileKind
) -> tuple[DocFile, int | None]:
    """Download one file of a document. One request, never retried.

    Returns:
        The file, and the downloads left on the account when Perunio says so.

    Raises:
        InvalidKey: Perunio does not serve this kind of document.
        NotFound: Perunio has no such document.
        AuthFailed: The API key or the SOL credentials were refused.
        QuotaExhausted: The account has no downloads left.
        ProviderUnavailable: Perunio could not be reached or could not answer.
        SourceChanged: The answer is neither the file nor a known error.

        Each error's ``may_have_billed`` says whether the download may have been charged.
    """
    if key.tipo == _TIPO_GUIA:
        raise InvalidKey("invalid tipo: Perunio does not serve guías")
    url = (
        f"{BASE_URL}/{_REGISTROS[key.modo]}/{key.ruc_emisor}/{key.tipo}"
        f"/{key.serie}/{key.numero}/{kind.value}"
    )
    headers = {"Authorization": f"Bearer {api_key.get_secret_value()}"}
    status: int | None = None
    failure: SunatError | None = None
    try:
        async with client.stream(
            "GET", url, headers=headers, follow_redirects=False
        ) as response:
            status = response.status_code
            if status != httpx.codes.OK:
                failure = await _error_for(response)
            else:
                content = await _read_capped(response)
                disposition = response.headers.get("Content-Disposition", "")
                credits_header = response.headers.get(CREDITS_HEADER, "")
    except httpx.HTTPError as error:
        # An error status already says what happened, whatever fails after it.
        if failure is None:
            never_sent = status is None and isinstance(error, _NEVER_SENT)
            # The httpx error holds the request and its key, so it is not chained.
            raise ProviderUnavailable(
                f"Perunio request failed: {type(error).__name__}",
                may_have_billed=not never_sent,
            ) from None
    if failure is not None:
        raise failure

    start = content.removeprefix(_UTF8_BOM).lstrip()
    if not start.startswith(_SIGNATURES[kind]):
        raise SourceChanged(
            f"Perunio's answer is not a {kind.value} file", may_have_billed=True
        )
    file = DocFile(
        kind=kind,
        filename=_name_from(disposition) or _fallback_name(key, kind, start),
        content=content,
        sha256=hashlib.sha256(content).hexdigest(),
    )
    return file, _header_count(credits_header)


def _header_count(value: str) -> int | None:
    return int(value) if _HEADER_COUNT.fullmatch(value) else None


async def _error_for(response: httpx.Response) -> SunatError:
    status = response.status_code
    code = await _read_error_code(response)
    message = f"Perunio answered HTTP {status}"
    if code is not None:
        message = f"{message} {code}"
    if status == httpx.codes.TOO_MANY_REQUESTS or response.is_server_error:
        retry_after = _header_count(response.headers.get("Retry-After", ""))
        return ProviderUnavailable(message, retry_after=retry_after)
    error_class = _ERRORS_BY_CODE.get((status, code or ""))
    if error_class is None:
        refused = (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN)
        error_class = AuthFailed if status in refused else SourceChanged
    return error_class(message)


async def _read_error_code(response: httpx.Response) -> str | None:
    """Return the error body's code, or None when it is unreadable or not a plain code."""
    body = bytearray()
    try:
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > MAX_ERROR_BYTES:
                return None
    except httpx.HTTPError:
        return None
    try:
        code = _ErrorBody.model_validate_json(bytes(body)).error.codigo
    except ValidationError:
        return None
    return code if _ERROR_CODE.fullmatch(code) else None


async def _read_capped(response: httpx.Response) -> bytes:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > MAX_FILE_BYTES:
            raise SourceChanged("Perunio's file is too large", may_have_billed=True)
    return bytes(body)


def _name_from(disposition: str) -> str | None:
    match = _DISPOSITION_NAME.search(disposition)
    if match is None:
        return None
    quoted, bare = match.groups()
    name = quoted if quoted is not None else bare.strip()
    return name if _SAFE_NAME.fullmatch(name) else None


def _fallback_name(key: DocKey, kind: FileKind, start: bytes) -> str:
    stem = f"{key.ruc_emisor}-{key.tipo}-{key.serie}-{key.numero}"
    if kind is not FileKind.cdr:
        return f"{stem}.{kind.value}"
    extension = "zip" if start.startswith(_ZIP_MAGIC) else "xml"
    return f"R-{stem}.{extension}"
