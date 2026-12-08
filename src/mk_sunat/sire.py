"""SUNAT's SIRE API: export a period's proposal and read it. Answers are untrusted.

The request shapes are not verified against SUNAT (see ``docs/plan-sunat-sire.md``).

No traceback may hold a credential or the token, so the function that sends a request
returns its errors instead of raising them, and no library exception is chained.
"""

import asyncio
import re
import traceback
from collections.abc import Mapping
from dataclasses import dataclass

import httpx
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
)

from mk_sunat._http import BearerAuth, header_count, is_compressed, read_capped
from mk_sunat.config import SunatConfig
from mk_sunat.errors import AuthFailed, ProviderUnavailable, SourceChanged, SunatError
from mk_sunat.sire_txt import Register, leer_propuesta
from mk_sunat.types import RegisterEntry, is_valid_ruc

_TOKEN_URL = "https://api-seguridad.sunat.gob.pe/v1/clientessol/{}/oauth2/token/"
_SCOPE = "https://api-sire.sunat.gob.pe"
_BASE_URL = "https://api-sire.sunat.gob.pe/v1/contribuyente/migeigv/libros"
_MASSIVE_URL = f"{_BASE_URL}/rvierce/gestionprocesosmasivos/web/masivo"
_TICKETS_URL = f"{_MASSIVE_URL}/consultaestadotickets"
_DOWNLOAD_URL = f"{_MASSIVE_URL}/archivoreporte"
_ORIGIN_API = "2"
_TXT_FILE = "0"
_MAX_JSON_BYTES = 1024 * 1024
_MAX_ZIP_BYTES = 10 * 1024 * 1024
_MAX_ECHOED_LENGTH = 200
_POLL_SECONDS = 2.0
_STATES_READY = frozenset({"04", "06"})
_STATE_FAILED = "03"
# SUNAT's ways of saying the period has no documents.
_NOTHING_TO_EXPORT = frozenset({"1070", "1124", "1518"})
_PERIOD = re.compile(r"20[0-9]{2}(0[1-9]|1[0-2])")
# It becomes part of the token URL's path.
_CLIENT_ID = re.compile(r"[A-Za-z0-9-]{1,100}")
_ACCESS_TOKEN = re.compile(r"[!-~]{1,8192}")
_TICKET = re.compile(r"[0-9A-Za-z-]{1,40}")
_ERROR_CODE = re.compile(r"[0-9]{1,6}")


@dataclass(frozen=True)
class _Book:
    export_path: str
    export_params: Mapping[str, str]
    cod_libro: str


_BOOKS: dict[Register, _Book] = {
    "compras": _Book(
        "rce/propuesta/web/propuesta/{}/exportacioncomprobantepropuesta",
        {"codTipoArchivo": _TXT_FILE, "codOrigenEnvio": _ORIGIN_API},
        "080000",
    ),
    "ventas": _Book(
        "rvie/propuesta/web/propuesta/{}/exportapropuesta",
        {"codTipoArchivo": _TXT_FILE},
        "140000",
    ),
}


@dataclass(frozen=True)
class _Credentials:
    ruc: str
    username: SecretStr
    password: SecretStr
    client_id: str
    client_secret: SecretStr


@dataclass(frozen=True)
class _Reply:
    status: int
    body: bytes


class _Answer(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True, coerce_numbers_to_str=True)


class _Token(_Answer):
    access_token: SecretStr

    @field_validator("access_token")
    @classmethod
    def _header_safe(cls, token: SecretStr) -> SecretStr:
        # It goes into a header: printable ASCII of a sane size only.
        if not _ACCESS_TOKEN.fullmatch(token.get_secret_value()):
            raise ValueError("unusable access token")
        return token


class _Export(_Answer):
    num_ticket: str = Field(validation_alias="numTicket")


class _File(_Answer):
    name: str = Field(
        validation_alias="nomArchivoReporte",
        min_length=1,
        max_length=_MAX_ECHOED_LENGTH,
    )
    # SUNAT's manuals spell this key both ways.
    kind: str | None = Field(
        default=None,
        validation_alias=AliasChoices("codTipoArchivoReporte", "codTipoAchivoReporte"),
        max_length=_MAX_ECHOED_LENGTH,
    )


class _Ticket(_Answer):
    num_ticket: str = Field(validation_alias="numTicket")
    state: str = Field(validation_alias="codEstadoProceso")
    process: str | None = Field(
        default=None, validation_alias="codProceso", max_length=_MAX_ECHOED_LENGTH
    )
    files: list[_File] | None = Field(default=None, validation_alias="archivoReporte")

    @field_validator("state")
    @classmethod
    def _two_digits(cls, state: str) -> str:
        # A state sent as a number loses its leading zero.
        return state.zfill(2)


class _Tickets(_Answer):
    records: list[_Ticket] = Field(validation_alias="registros")


class _ErrorItem(_Answer):
    cod: str


class _ErrorBody(_Answer):
    errors: list[_ErrorItem]


async def list_register(
    cfg: SunatConfig,
    register: Register,
    period: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[RegisterEntry]:
    """List a period of the purchase or sales register, from SUNAT's SIRE proposal.

    This is what SUNAT proposes for the period, not what was filed. SUNAT builds the
    export in the background and the call waits for it. Nothing is retried or kept, so
    a call after a timeout asks for a new export.

    Args:
        cfg: Needs ``sol_ruc``, ``sol_user``, ``sol_password``, ``sire_client_id`` and
            ``sire_client_secret``. Its ``timeout_seconds`` bounds the whole call.
        register: ``"compras"`` or ``"ventas"``.
        period: The tax period, ``YYYYMM``.
        client: Used and left open. Without it, one is created and closed here. It
            carries the credentials, so it must verify TLS and not log request bodies.

    Raises:
        ValueError: ``register`` or ``period`` is not valid.
        AuthFailed: A credential is missing, malformed or refused.
        ProviderUnavailable: SUNAT could not be reached, could not answer, or the
            export was not ready in time.
        SourceChanged: An answer, the file or one of its rows is not what is
            expected.
    """
    if register not in _BOOKS:
        raise ValueError("register must be 'compras' or 'ventas'")
    if not _PERIOD.fullmatch(period):
        raise ValueError("period must be YYYYMM")
    credentials = _credentials(cfg)
    if client is not None:
        return await _list(cfg, client, credentials, register, period)
    async with httpx.AsyncClient(timeout=cfg.timeout_seconds) as owned:
        return await _list(cfg, owned, credentials, register, period)


def _credentials(cfg: SunatConfig) -> _Credentials:
    values = [
        secret.get_secret_value() if secret is not None else ""
        for secret in (
            cfg.sol_ruc,
            cfg.sol_user,
            cfg.sol_password,
            cfg.sire_client_id,
            cfg.sire_client_secret,
        )
    ]
    ruc, user, password, client_id, client_secret = values
    del values
    if not (
        is_valid_ruc(ruc)
        and user
        and password
        and client_secret
        and _CLIENT_ID.fullmatch(client_id)
    ):
        del user, password, client_id, client_secret
        raise AuthFailed("SIRE credentials are missing or malformed")
    return _Credentials(
        ruc=ruc,
        # The RUC followed by the SOL user, with no separator.
        username=SecretStr(ruc + user),
        password=SecretStr(password),
        client_id=client_id,
        client_secret=SecretStr(client_secret),
    )


async def _list(
    cfg: SunatConfig,
    client: httpx.AsyncClient,
    credentials: _Credentials,
    register: Register,
    period: str,
) -> list[RegisterEntry]:
    timed_out = False
    entries: list[RegisterEntry] = []
    try:
        async with asyncio.timeout(cfg.timeout_seconds):
            content = await _export(client, credentials, _BOOKS[register], period)
            if content is not None:
                # A thread can't be cancelled: past the deadline its result is dropped.
                entries = await asyncio.to_thread(
                    leer_propuesta, content, register, credentials.ruc, period
                )
    except TimeoutError:
        timed_out = True
    if timed_out:
        # Raised outside the except: the chained cancellation's frames hold the request.
        raise ProviderUnavailable("SIRE did not finish the export in time")
    return entries


async def _export(
    client: httpx.AsyncClient, credentials: _Credentials, book: _Book, period: str
) -> bytes | None:
    """The zip of the period's proposal, or None when there is nothing to export."""
    auth = BearerAuth(await _token(client, credentials))
    reply = await _send(
        client,
        "GET",
        f"{_BASE_URL}/{book.export_path.format(period)}",
        auth=auth,
        params=book.export_params,
    )
    if isinstance(reply, SunatError):
        raise reply
    if reply.status == httpx.codes.UNPROCESSABLE_ENTITY:
        codes = _error_codes(reply.body)
        if codes and codes <= _NOTHING_TO_EXPORT:
            return None
    ticket = _parse(_Export, reply).num_ticket
    if not _TICKET.fullmatch(ticket):
        raise SourceChanged("SIRE gave an unusable ticket")
    ready = await _wait_for(client, auth, book, period, ticket)
    if ready.files is None or len(ready.files) != 1 or ready.process is None:
        raise SourceChanged("SIRE finished the export without exactly one file")
    download = await _send(
        client,
        "GET",
        _DOWNLOAD_URL,
        auth=auth,
        params={
            "nomArchivoReporte": ready.files[0].name,
            "codTipoArchivoReporte": ready.files[0].kind or "",
            "perTributario": period,
            "codProceso": ready.process,
            "numTicket": ticket,
            "codLibro": book.cod_libro,
        },
        limit=_MAX_ZIP_BYTES,
    )
    if isinstance(download, SunatError):
        raise download
    if download.status != httpx.codes.OK:
        raise _status_changed(download)
    return download.body


async def _token(client: httpx.AsyncClient, credentials: _Credentials) -> SecretStr:
    reply = await _send(
        client,
        "POST",
        _TOKEN_URL.format(credentials.client_id),
        # An empty auth, so the client's own is not sent here.
        auth=httpx.Auth(),
        form={
            "grant_type": SecretStr("password"),
            "scope": SecretStr(_SCOPE),
            "client_id": SecretStr(credentials.client_id),
            "client_secret": credentials.client_secret,
            "username": credentials.username,
            "password": credentials.password,
        },
    )
    if isinstance(reply, SunatError):
        raise reply
    # OAuth answers 400 for a refused password or client.
    if reply.status == httpx.codes.BAD_REQUEST:
        raise AuthFailed("SIRE refused the credentials: HTTP 400")
    answer = _read(_Token, reply)
    # The body can hold a token even when it is refused, and a traceback keeps locals.
    del reply
    if isinstance(answer, SunatError):
        raise answer
    return answer.access_token


async def _wait_for(
    client: httpx.AsyncClient,
    auth: BearerAuth,
    book: _Book,
    period: str,
    ticket: str,
) -> _Ticket:
    """Poll until the export is ready. The caller's timeout ends the wait."""
    while True:
        reply = await _send(
            client,
            "GET",
            _TICKETS_URL,
            auth=auth,
            params={
                "perIni": period,
                "perFin": period,
                "page": "1",
                "perPage": "20",
                "numTicket": ticket,
                "codLibro": book.cod_libro,
                "codOrigenEnvio": _ORIGIN_API,
            },
        )
        if isinstance(reply, SunatError):
            raise reply
        for record in _parse(_Tickets, reply).records:
            if record.num_ticket != ticket:
                continue
            if record.state in _STATES_READY:
                return record
            if record.state == _STATE_FAILED:
                raise SourceChanged("SIRE's export ended with errors")
        await asyncio.sleep(_POLL_SECONDS)


async def _send(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    auth: httpx.Auth,
    params: Mapping[str, str] | None = None,
    form: Mapping[str, SecretStr] | None = None,
    limit: int | None = None,
) -> _Reply | SunatError:
    """Send one request. A failure is returned, not raised."""
    reply: _Reply | None = None
    failure: SunatError | None = None
    try:
        # Compression is refused: a small compressed body could expand far past the cap.
        async with client.stream(
            method,
            url,
            params=params,
            data=None
            if form is None
            else {name: value.get_secret_value() for name, value in form.items()},
            headers={"Accept-Encoding": "identity"},
            auth=auth,
            follow_redirects=False,
        ) as response:
            failure = _status_error(response)
            if failure is None:
                body = await read_capped(
                    response.aiter_bytes(), limit or _MAX_JSON_BYTES
                )
                if body is None:
                    failure = SourceChanged("SIRE's answer is too large")
                else:
                    reply = _Reply(response.status_code, body)
    except httpx.HTTPError as error:
        # Built, not raised: the httpx error holds the request and its credentials.
        failure = failure or ProviderUnavailable(
            f"SIRE request failed: {type(error).__name__}"
        )
    except BaseException as error:
        # A cancellation or a closed client passes through, but httpx's finished
        # frames hold the request and its credentials.
        traceback.clear_frames(error.__traceback__)
        raise
    if failure is not None or reply is None:
        return failure or ProviderUnavailable("SIRE gave no answer")
    return reply


def _status_error(response: httpx.Response) -> SunatError | None:
    """The error that the status and headers alone settle, if any."""
    status = response.status_code
    message = f"SIRE answered HTTP {status}"
    if status == httpx.codes.TOO_MANY_REQUESTS or response.is_server_error:
        return ProviderUnavailable(
            message,
            retry_after=header_count(response.headers.get("Retry-After", "")),
        )
    if status in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
        return AuthFailed(message)
    if is_compressed(response):
        return SourceChanged("SIRE compressed its answer")
    return None


def _read[Model: _Answer](model: type[Model], reply: _Reply) -> Model | SunatError:
    """Validate a 200 answer. A failure is returned, so no traceback keeps the body."""
    if reply.status != httpx.codes.OK:
        return _status_changed(reply)
    try:
        return model.model_validate_json(reply.body)
    except ValidationError:
        return SourceChanged("SIRE's answer is not the expected JSON")


def _parse[Model: _Answer](model: type[Model], reply: _Reply) -> Model:
    answer = _read(model, reply)
    if isinstance(answer, SunatError):
        raise answer
    return answer


def _status_changed(reply: _Reply) -> SourceChanged:
    codes = " ".join(sorted(_error_codes(reply.body)))
    return SourceChanged(f"SIRE answered HTTP {reply.status} {codes}".rstrip())


def _error_codes(body: bytes) -> frozenset[str]:
    """The numeric codes of an error body, or none when it is not one."""
    try:
        errors = _ErrorBody.model_validate_json(body).errors
    except ValidationError:
        return frozenset()
    return frozenset(item.cod for item in errors if _ERROR_CODE.fullmatch(item.cod))
