"""Look up a RUC in padrón rows that the caller stores."""

import asyncio
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from mk_sunat.config import SunatConfig
from mk_sunat.errors import InvalidRuc, NotFound, ProviderUnavailable
from mk_sunat.padron import Contribuyente, LocalAnexo, componer_direccion
from mk_sunat.types import Establishment, Taxpayer, is_valid_ruc

_UBIGEO = re.compile(r"[0-9]{6}")


@dataclass(frozen=True)
class PadronMatch:
    """What the padrón holds for one RUC; ``descargado_at`` is timezone-aware."""

    contribuyente: Contribuyente
    locales: tuple[LocalAnexo, ...]
    descargado_at: datetime


class PadronSource(Protocol):
    """The caller's store of padrón rows.

    Its rows must come from a download that was read to the end without an error,
    since a damaged file may fail only after the last row.
    """

    async def buscar(self, ruc: str) -> PadronMatch | None:
        """Return the rows stored for ``ruc``, or None when there are none.

        It must not block the event loop (run a sync database call in a thread) and
        must let cancellation through, or the lookup's timeout can't end it.
        """
        ...


async def lookup_ruc(cfg: SunatConfig, ruc: str, *, source: PadronSource) -> Taxpayer:
    """Say what the padrón holds for a RUC. The library makes no network call.

    Args:
        cfg: Its ``timeout_seconds`` bounds the call to the source.
        ruc: The 11 digits to look up.
        source: Where the stored padrón rows are.

    Raises:
        InvalidRuc: ``ruc`` is not a valid RUC. The source is not called.
        NotFound: The source has no rows for the RUC.
        ProviderUnavailable: The source took too long.
        ValueError: The source's match is for another RUC, or its date has no timezone.

        Other errors of the source pass through.
    """
    if not is_valid_ruc(ruc):
        raise InvalidRuc("invalid RUC")
    match = await _buscar(cfg, ruc, source)
    if match is None:
        raise NotFound("the padrón has no such RUC")
    return _to_taxpayer(ruc, match)


async def _buscar(
    cfg: SunatConfig, ruc: str, source: PadronSource
) -> PadronMatch | None:
    try:
        async with asyncio.timeout(cfg.timeout_seconds) as deadline:
            return await source.buscar(ruc)
    except TimeoutError:
        if not deadline.expired():
            raise
    # Raised outside the except, so the source's frames and their rows are not chained.
    raise ProviderUnavailable("the padrón source timed out")


def _to_taxpayer(ruc: str, match: PadronMatch) -> Taxpayer:
    fila = match.contribuyente
    if fila.ruc != ruc or any(local.ruc != ruc for local in match.locales):
        raise ValueError("the padrón match is for another RUC")
    if match.descargado_at.utcoffset() is None:
        raise ValueError("descargado_at must have a timezone")
    return Taxpayer(
        ruc=ruc,
        razon_social=fila.razon_social,
        estado=fila.estado,
        condicion=fila.condicion,
        direccion_fiscal=componer_direccion(fila),
        establishments=tuple(_to_establishment(local) for local in match.locales),
        source="padron",
        fetched_at=match.descargado_at,
    )


def _to_establishment(local: LocalAnexo) -> Establishment:
    return Establishment(
        codigo=None,
        tipo=None,
        direccion=componer_direccion(local),
        ubigeo=local.ubigeo if _UBIGEO.fullmatch(local.ubigeo) else None,
    )
