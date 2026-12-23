"""Typed inputs and results of the library."""

import datetime
import re
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from mk_sunat.errors import InvalidKey

_RUC_PATTERN = re.compile(r"[0-9]{11}")
_RUC_WEIGHTS = (5, 4, 3, 2, 7, 6, 5, 4, 3, 2)
_SERIE_PATTERN = re.compile(r"[A-Z0-9]{4}")
_MAX_NUMERO = 99_999_999  # a correlativo has at most 8 digits
# factura, boleta, nota de crédito, nota de débito, guía de remisión
_TIPOS = frozenset({"01", "03", "07", "08", "09"})


def is_valid_ruc(ruc: str) -> bool:
    """Whether this is 11 ASCII digits with the right check digit."""
    if not _RUC_PATTERN.fullmatch(ruc):
        return False
    total = sum(
        int(digit) * weight for digit, weight in zip(ruc, _RUC_WEIGHTS, strict=False)
    )
    # A remainder of 10 gives check digit 0, and 11 gives 1.
    return int(ruc[-1]) == (11 - total % 11) % 10


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


ValidationState = Literal["accepted", "not_found", "unknown"]


class Validation(_Frozen):
    """What apiperu said SUNAT knows about a document."""

    estado: ValidationState
    #: SUNAT's state code as received. ``unknown`` is any code but "1" and "0".
    codigo: str


class FileKind(StrEnum):
    """Which file of a document this is."""

    pdf = "pdf"
    xml = "xml"
    cdr = "cdr"


class DocKey(_Frozen):
    """Identifies one document.

    Raises:
        InvalidKey: A field has a valid type but not a valid value.
    """

    ruc_emisor: str
    tipo: str
    serie: str
    numero: int
    modo: Literal["recibido", "emitido"]

    @field_validator("serie")
    @classmethod
    def _upper_serie(cls, serie: str) -> str:
        # Only ASCII is upper-cased: str.upper() turns "ﬀ01" into "FF01".
        return serie.upper() if serie.isascii() else serie

    @model_validator(mode="after")
    def _check_fields(self) -> Self:
        checks = (
            ("ruc_emisor", is_valid_ruc(self.ruc_emisor)),
            ("tipo", self.tipo in _TIPOS),
            ("serie", _SERIE_PATTERN.fullmatch(self.serie) is not None),
            ("numero", 1 <= self.numero <= _MAX_NUMERO),
        )
        for field, is_valid in checks:
            if not is_valid:
                raise InvalidKey(f"invalid {field}")
        return self


class DocFile(_Frozen):
    """One downloaded file."""

    kind: FileKind
    filename: str
    content: bytes = Field(repr=False)
    sha256: str


class Fetched(_Frozen):
    """The files downloaded for one document."""

    key: DocKey
    files: tuple[DocFile, ...]
    provider: Literal["perunio", "sol"]
    fetched_at: AwareDatetime
    credits_left: int | None


class Establishment(_Frozen):
    """A taxpayer's branch (anexo). The padrón gives no codigo and no tipo."""

    codigo: str | None
    tipo: str | None
    direccion: str
    ubigeo: str | None


class Taxpayer(_Frozen):
    """What a source says about one RUC; ``fetched_at`` dates the data."""

    ruc: str
    razon_social: str
    estado: str
    condicion: str
    direccion_fiscal: str
    establishments: tuple[Establishment, ...]
    source: Literal["padron"]
    fetched_at: AwareDatetime


class RegisterEntry(_Frozen):
    """One row of the SIRE purchase or sales register.

    The text fields are as the register gives them, stripped and not validated, so a
    row may not make a ``DocKey``; ``""`` means none. ``numero`` and ``numero_final``
    keep their leading zeros, and ``numero_final`` ends a range. ``ruc_emisor`` in
    purchases is the supplier's document, which may not be a RUC.
    ``tipo_doc_contraparte`` is SUNAT's identity document code (such as ``6`` RUC or
    ``1`` DNI), and ``ruc_contraparte`` that document's number, whatever its type.

    ``base``, ``igv`` and ``total`` are in the currency the taxpayer keeps its books in
    (soles for almost all), even when ``moneda`` is another. ``base`` and ``igv`` cover
    taxed operations only, so ``total`` can be larger than their sum.

    The text is untrusted: escape it for HTML, CSV (a name may start with ``=``) and
    logs, and check a document number before treating it as a RUC.
    """

    ruc_emisor: str
    tipo: str
    serie: str
    numero: str
    numero_final: str
    modo: Literal["recibido", "emitido"]
    fecha_emision: date
    moneda: str
    base: Decimal
    igv: Decimal
    total: Decimal
    tipo_doc_contraparte: str
    ruc_contraparte: str
    razon_social_contraparte: str


class ExchangeRate(BaseModel):
    """SUNAT's rate for US dollars in soles, exactly as published."""

    model_config = ConfigDict(frozen=True)

    #: The date asked for, and the date the rate is listed under.
    date: datetime.date
    published_for: datetime.date
    compra: Decimal = Field(gt=0)
    venta: Decimal = Field(gt=0)
    source: str
