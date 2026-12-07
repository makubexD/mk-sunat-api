"""Steps 5 and 6: downloading one file from Perunio."""

import gzip
import hashlib
import json
import traceback
from collections.abc import AsyncIterator, Callable
from typing import Literal

import httpx
import pytest
from pydantic import SecretStr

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
from mk_sunat.perunio import MAX_FILE_BYTES, download_file
from mk_sunat.types import DocFile, DocKey, FileKind

API_KEY = SecretStr("synthetic-key")
PDF = b"%PDF-1.7 ejemplo"
CREDITS = "X-Perunio-Descargas-Restantes"

Handler = Callable[[httpx.Request], httpx.Response]


def make_key(
    tipo: str = "01", modo: Literal["recibido", "emitido"] = "recibido"
) -> DocKey:
    return DocKey(
        ruc_emisor="20000000001", tipo=tipo, serie="F001", numero=7, modo=modo
    )


def answering(
    content: bytes = PDF, status: int = 200, headers: dict[str, str] | None = None
) -> tuple[Handler, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, content=content, headers=headers)

    return handler, requests


async def download(
    handler: Handler,
    key: DocKey | None = None,
    kind: FileKind = FileKind.pdf,
    *,
    follow_redirects: bool = False,
) -> tuple[DocFile, int | None]:
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(
        transport=transport, follow_redirects=follow_redirects
    ) as client:
        return await download_file(client, API_KEY, key or make_key(), kind, [])


@pytest.mark.parametrize(
    ("modo", "registro"), [("recibido", "rce"), ("emitido", "rvie")]
)
async def test_request_is_sent_once(
    modo: Literal["recibido", "emitido"], registro: str
) -> None:
    """Step 5: one GET to the documented URL, with the bearer key and no query."""
    handler, requests = answering()

    await download(handler, make_key(modo=modo))

    [request] = requests
    assert request.method == "GET"
    assert str(request.url) == (
        f"https://api.perunio.pe/v1/comprobantes/{registro}/20000000001/01/F001/7/pdf"
    )
    assert request.headers["Authorization"] == "Bearer synthetic-key"


async def test_file_and_credits_are_returned() -> None:
    """Step 5: the file keeps the quoted name, its sha256 and the downloads left."""
    handler, _ = answering(
        headers={
            "Content-Disposition": 'attachment; filename="ejemplo-1.pdf"',
            CREDITS: "7",
        }
    )

    file, credits_left = await download(handler)

    assert file.kind is FileKind.pdf
    assert file.filename == "ejemplo-1.pdf"
    assert file.content == PDF
    assert file.sha256 == hashlib.sha256(PDF).hexdigest()
    assert credits_left == 7


async def test_unquoted_name_is_kept() -> None:
    """Step 5: an unquoted file name is accepted."""
    handler, _ = answering(
        headers={"Content-Disposition": "attachment; filename=ejemplo-2.pdf"}
    )

    file, _ = await download(handler)

    assert file.filename == "ejemplo-2.pdf"


@pytest.mark.parametrize("headers", [{}, {CREDITS: "abc"}, {CREDITS: "-1"}])
async def test_unreadable_credits_are_none(headers: dict[str, str]) -> None:
    """Step 5: a missing or bad downloads-left header gives None."""
    handler, _ = answering(headers=headers)

    _, credits_left = await download(handler)

    assert credits_left is None


@pytest.mark.parametrize(
    "headers",
    [
        {"Content-Disposition": 'attachment; filename="../x.pdf"'},
        {"Content-Disposition": 'attachment; filename=".hidden"'},
        {},
    ],
)
async def test_unsafe_or_missing_name_uses_fallback(headers: dict[str, str]) -> None:
    """Step 5: an unsafe or missing file name is replaced."""
    handler, _ = answering(headers=headers)

    file, _ = await download(handler)

    assert file.filename == "20000000001-01-F001-7.pdf"


@pytest.mark.parametrize(
    ("kind", "content", "filename"),
    [
        (FileKind.xml, b"\xef\xbb\xbf \n<ejemplo/>", "20000000001-01-F001-7.xml"),
        (FileKind.cdr, b"<ejemplo/>", "R-20000000001-01-F001-7.xml"),
        (FileKind.cdr, b"PK\x03\x04ejemplo", "R-20000000001-01-F001-7.zip"),
    ],
)
async def test_fallback_name_follows_kind_and_body(
    kind: FileKind, content: bytes, filename: str
) -> None:
    """Step 5: the fallback name depends on the kind and, for a cdr, the body."""
    handler, _ = answering(content)

    file, _ = await download(handler, kind=kind)

    assert file.filename == filename
    assert file.content == content


async def test_guia_is_refused_before_any_request() -> None:
    """Steps 5 and 8: Perunio does not serve guías, and the key may be right."""
    handler, requests = answering()

    with pytest.raises(NotDownloadable, match="tipo"):
        await download(handler, make_key(tipo="09"))

    assert requests == []


@pytest.mark.parametrize(
    "content",
    [b"", b"<html>ejemplo</html>", b"%PDF-".ljust(MAX_FILE_BYTES + 1, b"0")],
    ids=["empty", "html", "too-large"],
)
async def test_wrong_body_is_refused_as_billed(content: bytes) -> None:
    """Step 5: an empty, wrong or oversize body may still have been charged."""
    handler, _ = answering(content)

    with pytest.raises(SourceChanged) as caught:
        await download(handler)

    assert caught.value.may_have_billed is True


async def test_body_at_the_size_limit_is_accepted() -> None:
    """Step 5: a body of exactly MAX_FILE_BYTES is accepted."""
    handler, _ = answering(b"%PDF-".ljust(MAX_FILE_BYTES, b"0"))

    file, _ = await download(handler)

    assert len(file.content) == MAX_FILE_BYTES


@pytest.mark.parametrize("follow_redirects", [False, True])
async def test_redirect_is_not_followed(follow_redirects: bool) -> None:
    """Step 5: the key never follows a redirect to another host."""
    handler, requests = answering(
        status=302, headers={"Location": "https://ejemplo.invalid/x"}
    )

    with pytest.raises(SourceChanged):
        await download(handler, follow_redirects=follow_redirects)

    assert len(requests) == 1


MENSAJE = "mensaje-de-ejemplo"
HTML = b"<html>ejemplo</html>"


def error_body(codigo: str) -> bytes:
    return json.dumps({"error": {"codigo": codigo, "mensaje": MENSAJE}}).encode()


class BrokenBody(httpx.AsyncByteStream):
    """A body that times out after its first bytes."""

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"%PDF-"
        raise httpx.ReadTimeout("synthetic timeout")


@pytest.mark.parametrize(
    ("status", "content", "error_class"),
    [
        (400, error_body("SOLICITUD_INVALIDA"), InvalidKey),
        (400, error_body("NO_DESCARGABLE"), NotDownloadable),
        (401, error_body("CUALQUIERA"), AuthFailed),
        (401, HTML, AuthFailed),
        (403, error_body("CUOTA_AGOTADA"), QuotaExhausted),
        (403, error_body("OTRO"), AuthFailed),
        (403, HTML, AuthFailed),
        (404, error_body("COMPROBANTE_NO_ENCONTRADO"), NotFound),
        (422, error_body("SUNAT_CREDENCIALES_RECHAZADAS"), AuthFailed),
        (422, error_body("SOL_DOBLE_FACTOR"), AuthFailed),
        (429, HTML, ProviderUnavailable),
        (404, error_body("NO_ENCONTRADO"), SourceChanged),
        (422, error_body("SUNAT_RECHAZO"), SourceChanged),
        (400, HTML, SourceChanged),
        (404, b'{"error": "ejemplo"}', SourceChanged),
        (204, b"", SourceChanged),
    ],
)
async def test_error_status_maps_to_unbilled_error(
    status: int, content: bytes, error_class: type[SunatError]
) -> None:
    """Step 6: each error answer has one error class, and nothing was charged."""
    handler, requests = answering(content, status)

    with pytest.raises(SunatError, match=f"HTTP {status}") as caught:
        await download(handler)

    assert type(caught.value) is error_class
    assert caught.value.may_have_billed is False
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("status", "content"),
    [(500, error_body("CUOTA_AGOTADA")), (502, HTML), (503, HTML), (504, b"")],
)
async def test_server_error_may_have_billed(status: int, content: bytes) -> None:
    """Review: any 5xx, whatever the body, may come after the download was charged."""
    handler, requests = answering(content, status)

    with pytest.raises(ProviderUnavailable, match=f"HTTP {status}") as caught:
        await download(handler)

    assert caught.value.may_have_billed is True
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("codigo", "message"),
    [
        ("SUNAT_RECHAZO", "Perunio answered HTTP 422 SUNAT_RECHAZO"),
        ("no es un codigo", "Perunio answered HTTP 422"),
        ("A" * 61, "Perunio answered HTTP 422"),
    ],
)
async def test_message_holds_only_status_and_plain_code(
    codigo: str, message: str
) -> None:
    """Step 6: the code is shown only when it looks like one."""
    handler, _ = answering(error_body(codigo), 422)

    with pytest.raises(SourceChanged) as caught:
        await download(handler)

    assert str(caught.value) == message


async def test_oversize_error_body_is_unreadable() -> None:
    """Step 6: at most 64 KiB of an error body is read."""
    content = error_body("CUOTA_AGOTADA") + b" " * 64 * 1024
    handler, _ = answering(content, 403)

    with pytest.raises(AuthFailed):
        await download(handler)


async def test_broken_error_body_keeps_the_status_row() -> None:
    """Step 6: a failure while reading an error body doesn't change the error."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, stream=BrokenBody())

    with pytest.raises(AuthFailed) as caught:
        await download(handler)

    assert caught.value.may_have_billed is False


@pytest.mark.parametrize(
    ("transport_error", "may_have_billed"),
    [
        (httpx.ConnectError, False),
        (httpx.ConnectTimeout, False),
        (httpx.PoolTimeout, False),
        (httpx.ReadTimeout, True),
        (httpx.RemoteProtocolError, True),
    ],
)
async def test_transport_error_before_the_status(
    transport_error: type[httpx.TransportError], may_have_billed: bool
) -> None:
    """Step 6: only a request that never left is surely unbilled."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise transport_error("synthetic failure", request=request)

    with pytest.raises(ProviderUnavailable) as caught:
        await download(handler)

    assert caught.value.may_have_billed is may_have_billed
    assert caught.value.retry_after is None


async def test_timeout_during_the_file_is_billed() -> None:
    """Step 6: a 200 body that is not read completely may have been charged."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=BrokenBody())

    with pytest.raises(ProviderUnavailable) as caught:
        await download(handler)

    assert caught.value.may_have_billed is True


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize(
    ("headers", "retry_after"),
    [
        ({"Retry-After": "30"}, 30),
        ({}, None),
        ({"Retry-After": "Thu, 15 Jan 2026 12:00:00 GMT"}, None),
    ],
)
async def test_retry_after_is_read_in_seconds(
    status: int, headers: dict[str, str], retry_after: int | None
) -> None:
    """Step 6: Retry-After is kept only as a number of seconds."""
    handler, _ = answering(HTML, status, headers)

    with pytest.raises(ProviderUnavailable) as caught:
        await download(handler)

    assert caught.value.retry_after == retry_after


def rejecting(request: httpx.Request) -> httpx.Response:
    return httpx.Response(401, content=error_body("CLAVE_INVALIDA"))


def failing(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout(
        f"{request.headers['Authorization']} {MENSAJE}", request=request
    )


@pytest.mark.parametrize("handler", [rejecting, failing])
async def test_errors_never_show_the_key_or_the_body(handler: Handler) -> None:
    """Step 6: neither str() nor the traceback holds the key or the body's mensaje."""
    with pytest.raises(SunatError) as caught:
        await download(handler)

    shown = str(caught.value) + "".join(traceback.format_exception(caught.value))
    assert API_KEY.get_secret_value() not in shown
    assert MENSAJE not in shown


class RawBody(httpx.AsyncByteStream):
    """A body sent as is, so the mock doesn't decode it while building the response."""

    def __init__(self, content: bytes) -> None:
        self.content = content

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.content


@pytest.mark.parametrize(
    ("status", "error_class", "may_have_billed"),
    [
        (200, SourceChanged, True),
        (403, AuthFailed, False),
        (500, ProviderUnavailable, True),
    ],
)
async def test_compressed_answer_is_not_decoded(
    status: int, error_class: type[SunatError], may_have_billed: bool
) -> None:
    """Review: a compressed body is refused unread, so it can't expand past the caps."""
    body = gzip.compress(gzip.compress(error_body("CUOTA_AGOTADA")))

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Accept-Encoding"] == "identity"
        return httpx.Response(
            status, headers={"Content-Encoding": "gzip, gzip"}, stream=RawBody(body)
        )

    with pytest.raises(error_class) as caught:
        await download(handler)

    assert caught.value.may_have_billed is may_have_billed


async def test_client_auth_does_not_replace_the_key() -> None:
    """Review: a caller client's own auth is not sent to Perunio."""
    handler, requests = answering()
    transport = httpx.MockTransport(handler)

    async with httpx.AsyncClient(
        transport=transport, auth=("otro", "ejemplo")
    ) as client:
        await download_file(client, API_KEY, make_key(), FileKind.pdf, [])

    assert requests[0].headers["Authorization"] == "Bearer synthetic-key"


@pytest.mark.parametrize("handler", [rejecting, failing])
async def test_errors_keep_no_request(handler: Handler) -> None:
    """Review: no chained error or library frame holds the key."""
    with pytest.raises(SunatError) as caught:
        await download(handler)

    assert caught.value.__context__ is None
    frame_locals = [
        repr(frame.f_locals)
        for frame, _ in traceback.walk_tb(caught.value.__traceback__)
        if frame.f_globals["__name__"].startswith("mk_sunat")
    ]
    assert frame_locals
    assert all(API_KEY.get_secret_value() not in shown for shown in frame_locals)


@pytest.mark.parametrize(
    ("kind", "content", "sent", "kept"),
    [
        (FileKind.pdf, PDF, "ejemplo.html", "20000000001-01-F001-7.pdf"),
        (FileKind.xml, b"<ejemplo/>", "ejemplo.svg", "20000000001-01-F001-7.xml"),
        (FileKind.cdr, b"<ejemplo/>", "ejemplo.zip", "R-20000000001-01-F001-7.xml"),
        (FileKind.pdf, PDF, "EJEMPLO.PDF", "EJEMPLO.PDF"),
    ],
)
async def test_name_is_kept_only_with_the_right_extension(
    kind: FileKind, content: bytes, sent: str, kept: str
) -> None:
    """Review: Perunio can't choose an extension that doesn't fit the file."""
    handler, _ = answering(content, headers={"Content-Disposition": f"filename={sent}"})

    file, _ = await download(handler, kind=kind)

    assert file.filename == kept
