"""Typed document keys and downloaded files."""

import re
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


def _is_valid_ruc(ruc: str) -> bool:
    if not _RUC_PATTERN.fullmatch(ruc):
        return False
    total = sum(
        int(digit) * weight for digit, weight in zip(ruc, _RUC_WEIGHTS, strict=False)
    )
    # A remainder of 10 gives check digit 0, and 11 gives 1.
    return int(ruc[-1]) == (11 - total % 11) % 10


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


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
            ("ruc_emisor", _is_valid_ruc(self.ruc_emisor)),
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
