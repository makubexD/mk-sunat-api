"""Perunio's document download API. Everything it returns is untrusted."""

import hashlib
import re

import httpx
from pydantic import SecretStr

from mk_sunat.errors import InvalidKey, SourceChanged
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
_CREDITS = re.compile(r"[0-9]{1,12}")


async def download_file(
    client: httpx.AsyncClient, api_key: SecretStr, key: DocKey, kind: FileKind
) -> tuple[DocFile, int | None]:
    """Download one file of a document. One request, never retried.

    Returns:
        The file, and the downloads left on the account when Perunio says so.

    Raises:
        InvalidKey: Perunio does not serve this kind of document.
        SourceChanged: The answer is not the file that was asked for.
    """
    if key.tipo == _TIPO_GUIA:
        raise InvalidKey("invalid tipo: Perunio does not serve guías")
    url = (
        f"{BASE_URL}/{_REGISTROS[key.modo]}/{key.ruc_emisor}/{key.tipo}"
        f"/{key.serie}/{key.numero}/{kind.value}"
    )
    headers = {"Authorization": f"Bearer {api_key.get_secret_value()}"}
    async with client.stream(
        "GET", url, headers=headers, follow_redirects=False
    ) as response:
        if response.status_code != httpx.codes.OK:
            raise SourceChanged(f"Perunio answered HTTP {response.status_code}")
        content = await _read_capped(response)
        disposition = response.headers.get("Content-Disposition", "")
        credits_header = response.headers.get(CREDITS_HEADER, "")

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
    credits_left = int(credits_header) if _CREDITS.fullmatch(credits_header) else None
    return file, credits_left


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
