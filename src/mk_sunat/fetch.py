"""Download the files of one document."""

import asyncio
import re
from datetime import UTC, datetime

import httpx
from pydantic import SecretStr

from mk_sunat.config import SunatConfig
from mk_sunat.errors import AuthFailed, ProviderUnavailable
from mk_sunat.perunio import download_file
from mk_sunat.types import DocFile, DocKey, Fetched, FileKind

_DEFAULT_KINDS = frozenset({FileKind.pdf})
# Visible ASCII: anything else can't go in a header, and the encoding error would show the key.
_API_KEY = re.compile(r"[!-~]+")


async def fetch_document(
    cfg: SunatConfig,
    key: DocKey,
    kinds: frozenset[FileKind] = _DEFAULT_KINDS,
    *,
    client: httpx.AsyncClient | None = None,
) -> Fetched:
    """Download a document's files one after another, in the order pdf, xml, cdr.

    Args:
        cfg: Its ``timeout_seconds`` bounds the whole call, all files together.
        key: The document to download.
        kinds: The files to download. Each one may be charged by the provider.
        client: Used and left open. Without it, one is created and closed here.

    Raises:
        ValueError: ``kinds`` is empty or unknown, or no configured provider is supported.
        SunatError: The first failed download. Its ``may_have_billed`` says whether the
            failed one may be charged.

        Whatever ends the call once downloading has started, a ``SunatError``, any other
        exception or a cancellation, keeps its type and gets a ``paid_files`` attribute
        with the files already downloaded.
    """
    if not kinds or not kinds <= set(FileKind):
        raise ValueError("kinds must be a non-empty set of FileKind")
    if "perunio" not in cfg.providers:
        raise ValueError("providers must include 'perunio', the only supported one")
    api_key = cfg.perunio_api_key
    if api_key is None or not _API_KEY.fullmatch(api_key.get_secret_value()):
        raise AuthFailed("the Perunio API key is missing or malformed")

    ordered = [kind for kind in FileKind if kind in kinds]
    files: list[DocFile] = []
    try:
        if client is not None:
            return await _fetch(cfg, client, api_key, key, ordered, files)
        async with httpx.AsyncClient(timeout=cfg.timeout_seconds) as owned:
            return await _fetch(cfg, owned, api_key, key, ordered, files)
    except BaseException as error:
        # BaseException, so a cancellation carries them too. It is always re-raised.
        error.paid_files = tuple(files)  # type: ignore[attr-defined]  # added to foreign types
        raise


async def _fetch(
    cfg: SunatConfig,
    client: httpx.AsyncClient,
    api_key: SecretStr,
    key: DocKey,
    kinds: list[FileKind],
    files: list[DocFile],
) -> Fetched:
    """Download ``kinds``, adding each file to ``files`` as soon as it arrives."""
    credits_left: int | None = None
    timed_out = False
    try:
        async with asyncio.timeout(cfg.timeout_seconds):
            for kind in kinds:
                file, credits_left = await download_file(client, api_key, key, kind)
                files.append(file)
    except TimeoutError:
        timed_out = True
    if timed_out:
        # Raised outside the except: the chained cancellation's frames hold the request and its key.
        # The request may or may not have left, so it counts as possibly billed.
        raise ProviderUnavailable("the download timed out", may_have_billed=True)
    return Fetched(
        key=key,
        files=tuple(files),
        provider="perunio",
        fetched_at=datetime.now(UTC),
        credits_left=credits_left,
    )
