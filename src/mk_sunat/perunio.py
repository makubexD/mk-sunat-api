"""Perunio's document download API. Everything it returns is untrusted."""

import hashlib
import re
from collections.abc import AsyncIterable, Callable, Generator
from dataclasses import dataclass
from typing import cast

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from mk_sunat.errors import (
    AuthFailed,
    InvalidKey,
    NotDownloadable,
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
    (400, "NO_DESCARGABLE"): NotDownloadable,
    (403, "CUOTA_AGOTADA"): QuotaExhausted,
    (404, "COMPROBANTE_NO_ENCONTRADO"): NotFound,
    (422, "SUNAT_CREDENCIALES_RECHAZADAS"): AuthFailed,
    (422, "SOL_DOBLE_FACTOR"): AuthFailed,
}
# Errors raised before the request leaves, so nothing can have been charged.
_NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class _BearerAuth(httpx.Auth):
    """Sets the key on the request. As the request's auth, it replaces the client's own."""

    def __init__(self, api_key: SecretStr) -> None:
        self._api_key = api_key

    def auth_flow(
        self, request: httpx.Request
    ) -> Generator[httpx.Request, httpx.Response]:
        request.headers["Authorization"] = f"Bearer {self._api_key.get_secret_value()}"
        yield request


@dataclass(frozen=True)
class _Answer:
    """A complete 200 answer."""

    content: bytes
    disposition: str
    credits_header: str


class _ErrorDetail(BaseModel):
    codigo: str


class _ErrorBody(BaseModel):
    error: _ErrorDetail


async def download_file(
    client: httpx.AsyncClient,
    api_key: SecretStr,
    key: DocKey,
    kind: FileKind,
    files: list[DocFile],
) -> tuple[DocFile, int | None]:
    """Download one file of a document. One request, never retried.

    The file is added to ``files`` as soon as it is read, before the response closes, so the
    caller keeps it even when the call then fails.

    Returns:
        The file, and the downloads left on the account when Perunio says so.

    Raises:
        InvalidKey: Perunio refused the request as invalid.
        NotDownloadable: The key may be right, but Perunio can't give the file,
            as with guías. It is an InvalidKey.
        NotFound: Perunio has no such document.
        AuthFailed: The API key or the SOL credentials were refused.
        QuotaExhausted: The account has no downloads left.
        ProviderUnavailable: Perunio could not be reached or could not answer.
        SourceChanged: The answer is neither the file nor a known error.

        Each error's ``may_have_billed`` says whether the download may have been charged.
    """
    if key.tipo == _TIPO_GUIA:
        raise NotDownloadable("invalid tipo: Perunio does not serve guías")
    url = (
        f"{BASE_URL}/{_REGISTROS[key.modo]}/{key.ruc_emisor}/{key.tipo}"
        f"/{key.serie}/{key.numero}/{kind.value}"
    )
    count_before = len(files)

    def keep(received: _Answer) -> None:
        content = received.content
        start = content.removeprefix(_UTF8_BOM).lstrip()
        if start.startswith(_SIGNATURES[kind]):
            files.append(
                DocFile(
                    kind=kind,
                    filename=_filename(received.disposition, key, kind, start),
                    content=content,
                    sha256=hashlib.sha256(content).hexdigest(),
                )
            )

    answer = await _exchange(client, api_key, url, keep)
    # Raised here, so the traceback keeps no frame that holds the request or its key.
    if isinstance(answer, SunatError):
        raise answer
    if len(files) == count_before:
        raise SourceChanged(
            f"Perunio's answer is not a {kind.value} file", may_have_billed=True
        )
    return files[-1], _header_count(answer.credits_header)


async def _exchange(
    client: httpx.AsyncClient,
    api_key: SecretStr,
    url: str,
    keep: Callable[[_Answer], None],
) -> _Answer | SunatError:
    """Send the one request. A failure is returned, not raised."""
    status: int | None = None
    failure: SunatError | None = None
    try:
        # Compression is refused: a small compressed body could expand far past the size cap.
        async with client.stream(
            "GET",
            url,
            headers={"Accept-Encoding": "identity"},
            auth=_BearerAuth(api_key),
            follow_redirects=False,
        ) as response:
            status = response.status_code
            if status != httpx.codes.OK:
                failure = await _error_for(response)
            elif _is_compressed(response):
                failure = SourceChanged(
                    "Perunio compressed its answer", may_have_billed=True
                )
            # The stream itself: httpx's own iterators close the response before returning,
            # and a failing close would lose a file already read. It isn't compressed here.
            elif (
                content := await _read_capped(
                    cast(httpx.AsyncByteStream, response.stream), MAX_FILE_BYTES
                )
            ) is None:
                failure = SourceChanged(
                    "Perunio's file is too large", may_have_billed=True
                )
            else:
                answer = _Answer(
                    content=content,
                    disposition=response.headers.get("Content-Disposition", ""),
                    credits_header=response.headers.get(CREDITS_HEADER, ""),
                )
                keep(answer)
    except httpx.HTTPError as error:
        # An error status already says what happened, whatever fails after it.
        if failure is None:
            never_sent = status is None and isinstance(error, _NEVER_SENT)
            # Built, not raised: the httpx error holds the request and its key.
            failure = ProviderUnavailable(
                f"Perunio request failed: {type(error).__name__}",
                may_have_billed=not never_sent,
            )
    return failure if failure is not None else answer


def _is_compressed(response: httpx.Response) -> bool:
    encoding: str = response.headers.get("Content-Encoding", "identity")
    return encoding.lower() != "identity"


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
        # A server error, such as a gateway's, can come after the download was charged.
        return ProviderUnavailable(
            message, may_have_billed=response.is_server_error, retry_after=retry_after
        )
    error_class = _ERRORS_BY_CODE.get((status, code or ""))
    if error_class is None:
        refused = (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN)
        error_class = AuthFailed if status in refused else SourceChanged
    return error_class(message)


async def _read_error_code(response: httpx.Response) -> str | None:
    """Return the error body's code, or None when it is unreadable or not a plain code."""
    if _is_compressed(response):
        return None
    try:
        body = await _read_capped(response.aiter_bytes(), MAX_ERROR_BYTES)
    except httpx.HTTPError:
        return None
    if body is None:
        return None
    try:
        code = _ErrorBody.model_validate_json(body).error.codigo
    except ValidationError:
        return None
    return code if _ERROR_CODE.fullmatch(code) else None


async def _read_capped(chunks: AsyncIterable[bytes], limit: int) -> bytes | None:
    """Return the body, or None when it is larger than the limit."""
    body = bytearray()
    async for chunk in chunks:
        body += chunk
        if len(body) > limit:
            return None
    return bytes(body)


def _name_from(disposition: str) -> str | None:
    match = _DISPOSITION_NAME.search(disposition)
    if match is None:
        return None
    quoted, bare = match.groups()
    name = quoted if quoted is not None else bare.strip()
    return name if _SAFE_NAME.fullmatch(name) else None


def _filename(disposition: str, key: DocKey, kind: FileKind, start: bytes) -> str:
    """Perunio's name when it is safe and fits the file, else one built from the key."""
    extension = kind.value
    if kind is FileKind.cdr:
        extension = "zip" if start.startswith(_ZIP_MAGIC) else "xml"
    name = _name_from(disposition)
    # The extension must match: whoever serves the file may pick its type from it.
    if name is not None and name.lower().endswith(f".{extension}"):
        return name
    prefix = "R-" if kind is FileKind.cdr else ""
    return f"{prefix}{key.ruc_emisor}-{key.tipo}-{key.serie}-{key.numero}.{extension}"
