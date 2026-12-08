"""Reads the zip of a SIRE proposal export. Everything in it is untrusted.

The column layout is not verified against SUNAT (see ``docs/plan-sunat-sire.md``), so a
header or a value that differs from it is refused rather than guessed.
"""

import io
import re
import zipfile
import zlib
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from mk_sunat.errors import InvalidKey, SourceChanged
from mk_sunat.types import DocKey, RegisterEntry

Register = Literal["compras", "ventas"]

_MAX_TXT_BYTES = 50_000_000
_COMPRESSIONS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_ENCRYPTED_FLAG = 1
# What zipfile and zlib raise on a damaged or truncated archive.
_ZIP_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    EOFError,
    OSError,
    NotImplementedError,
)
_AMOUNT = re.compile(r"-?[0-9]{1,15}(\.[0-9]{1,10})?")
_CURRENCY = re.compile(r"[A-Z]{3}")
_DATE = re.compile(r"[0-9]{2}/[0-9]{2}/[0-9]{4}")
_NUMERO = re.compile(r"[0-9]{1,12}")
_TIPO = re.compile(r"[0-9]{2}")


@dataclass(frozen=True)
class _Column:
    index: int
    label: str


@dataclass(frozen=True)
class _Layout:
    """Where each value the reader uses sits, and what the header calls it."""

    ruc: _Column
    periodo: _Column
    fecha: _Column
    tipo: _Column
    serie: _Column
    numero: _Column
    numero_final: _Column
    documento: _Column
    nombre: _Column
    base: tuple[_Column, ...]
    igv: tuple[_Column, ...]
    total: _Column
    moneda: _Column

    def columns(self) -> tuple[_Column, ...]:
        return (
            self.ruc,
            self.periodo,
            self.fecha,
            self.tipo,
            self.serie,
            self.numero,
            self.numero_final,
            self.documento,
            self.nombre,
            *self.base,
            *self.igv,
            self.total,
            self.moneda,
        )


_LAYOUTS: dict[Register, _Layout] = {
    "ventas": _Layout(
        ruc=_Column(0, "Ruc"),
        periodo=_Column(2, "Periodo"),
        fecha=_Column(4, "Fecha de emisión"),
        tipo=_Column(6, "Tipo CP/Doc."),
        serie=_Column(7, "Serie del CDP"),
        numero=_Column(8, "Nro CP o Doc. Nro Inicial (Rango)"),
        numero_final=_Column(9, "Nro Final (Rango)"),
        documento=_Column(11, "Nro Doc Identidad"),
        nombre=_Column(12, "Apellidos Nombres/ Razón Social"),
        # The discounts come negative, so each amount is a plain sum.
        base=(_Column(14, "BI Gravada"), _Column(15, "Dscto BI")),
        igv=(_Column(16, "IGV / IPM"), _Column(17, "Dscto IGV / IPM")),
        total=_Column(25, "Total CP"),
        moneda=_Column(26, "Moneda"),
    ),
    "compras": _Layout(
        ruc=_Column(0, "Ruc"),
        periodo=_Column(2, "Periodo"),
        fecha=_Column(4, "Fecha de emisión"),
        tipo=_Column(6, "Tipo CP/Doc."),
        serie=_Column(7, "Serie del CDP"),
        numero=_Column(9, "Nro CP o Doc. Nro Inicial (Rango)"),
        numero_final=_Column(10, "Nro Final (Rango)"),
        documento=_Column(12, "Nro Doc Identidad"),
        nombre=_Column(13, "Apellidos Nombres/ Razón Social"),
        # One pair per destination of the purchase: DG, DGNG and DNG.
        base=(
            _Column(14, "BI Gravado DG"),
            _Column(16, "BI Gravado DGNG"),
            _Column(18, "BI Gravado DNG"),
        ),
        igv=(
            _Column(15, "IGV / IPM DG"),
            _Column(17, "IGV / IPM DGNG"),
            _Column(19, "IGV / IPM DNG"),
        ),
        total=_Column(24, "Total CP"),
        moneda=_Column(25, "Moneda"),
    ),
}


def leer_propuesta(
    contenido: bytes, register: Register, ruc: str, period: str
) -> list[RegisterEntry]:
    """Return the rows of a downloaded proposal.

    Args:
        contenido: The zip as SUNAT sent it.
        register: Which register was asked for.
        ruc: The taxpayer's own RUC; every row must carry it.
        period: ``YYYYMM``; every row must carry it.

    Raises:
        SourceChanged: The file is not the expected layout, or a row can't be a
            ``RegisterEntry``. A partial register is never returned.
    """
    lines = _lines(_unzip(contenido))
    layout = _LAYOUTS[register]
    _check_header(lines[0].split("|"), layout)
    entries: list[RegisterEntry] = []
    misfit_tipos: list[str] = []
    for line in lines[1:]:
        fields = line.split("|")
        entry = _entry(fields, layout, register, ruc, period)
        if entry is None:
            misfit_tipos.append(fields[layout.tipo.index].strip())
        else:
            entries.append(entry)
    if misfit_tipos:
        tipos = sorted({tipo for tipo in misfit_tipos if _TIPO.fullmatch(tipo)})
        raise SourceChanged(
            f"sire: {len(misfit_tipos)} of {len(lines) - 1} rows don't fit "
            f"RegisterEntry (tipos: {', '.join(tipos)})"
        )
    return entries


def _unzip(contenido: bytes) -> bytes:
    data: bytes | None = None
    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as archive:
            members = archive.infolist()
            if (
                len(members) == 1
                and members[0].filename.lower().endswith(".txt")
                and members[0].compress_type in _COMPRESSIONS
                and not members[0].flag_bits & _ENCRYPTED_FLAG
                and members[0].file_size <= _MAX_TXT_BYTES
            ):
                with archive.open(members[0]) as text:
                    data = text.read(_MAX_TXT_BYTES + 1)
    except _ZIP_ERRORS:
        data = None
    if data is None or len(data) > _MAX_TXT_BYTES:
        raise SourceChanged("sire: the download is not the expected zip")
    return data


def _lines(data: bytes) -> list[str]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SourceChanged("sire: the file is not UTF-8") from None
    # SUNAT can put two byte order marks in front.
    lines = [line.removesuffix("\r") for line in text.lstrip("﻿").split("\n")]
    lines = [line for line in lines if line.strip()]
    if not lines:
        raise SourceChanged("sire: the file is empty")
    return lines


def _check_header(labels: list[str], layout: _Layout) -> None:
    for column in layout.columns():
        if (
            column.index >= len(labels)
            or labels[column.index].strip().casefold() != column.label.casefold()
        ):
            raise SourceChanged(f"sire: unexpected header at column {column.index + 1}")


def _entry(
    fields: list[str], layout: _Layout, register: Register, ruc: str, period: str
) -> RegisterEntry | None:
    """One row, or None when it is well formed but can't be a ``RegisterEntry``."""
    if len(fields) <= layout.moneda.index:
        raise SourceChanged("sire: a row is too short")

    def value(column: _Column) -> str:
        return fields[column.index].strip()

    if value(layout.ruc) != ruc or value(layout.periodo) != period:
        raise SourceChanged("sire: a row is of another RUC or period")
    fecha = _date(value(layout.fecha))
    base = sum((_amount(value(column)) for column in layout.base), Decimal())
    igv = sum((_amount(value(column)) for column in layout.igv), Decimal())
    total = _amount(value(layout.total))
    moneda = value(layout.moneda)
    # A "|" inside a name shifts the columns, and this is where it shows.
    if not _CURRENCY.fullmatch(moneda):
        raise SourceChanged("sire: a row has no currency code")
    documento = _blank_if_dash(value(layout.documento))
    numero = value(layout.numero)
    if not _NUMERO.fullmatch(numero):
        return None
    numero_final = value(layout.numero_final)
    if numero_final and not (
        _NUMERO.fullmatch(numero_final) and int(numero_final) == int(numero)
    ):
        return None
    try:
        key = DocKey(
            ruc_emisor=ruc if register == "ventas" else documento,
            tipo=value(layout.tipo),
            serie=value(layout.serie),
            numero=int(numero),
            modo="emitido" if register == "ventas" else "recibido",
        )
    except InvalidKey:
        return None
    return RegisterEntry(
        key=key,
        fecha_emision=fecha,
        moneda=moneda,
        base=base,
        igv=igv,
        total=total,
        ruc_contraparte=documento,
        razon_social_contraparte=_blank_if_dash(value(layout.nombre)),
    )


def _date(value: str) -> date:
    if _DATE.fullmatch(value):
        try:
            return datetime.strptime(value, "%d/%m/%Y").date()
        except ValueError:
            pass
    raise SourceChanged("sire: a row has an unreadable date")


def _amount(value: str) -> Decimal:
    if not value:
        return Decimal()
    if not _AMOUNT.fullmatch(value):
        raise SourceChanged("sire: a row has an unreadable amount")
    return Decimal(value)


def _blank_if_dash(value: str) -> str:
    return "" if value == "-" else value
