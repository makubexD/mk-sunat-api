"""Steps 5 and 6: downloading one file from Perunio."""

import hashlib
from collections.abc import Callable
from typing import Literal

import httpx
import pytest
from pydantic import SecretStr

from mk_sunat.errors import InvalidKey, SourceChanged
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
        return await download_file(client, API_KEY, key or make_key(), kind)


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
    """Step 5: Perunio does not serve guías."""
    handler, requests = answering()

    with pytest.raises(InvalidKey, match="tipo"):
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
