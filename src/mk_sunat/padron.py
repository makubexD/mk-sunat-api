"""Reads SUNAT's padrón zips, from a file the caller has already opened.

The caller downloads and stores them: nothing here fetches, extracts or keeps a file.
"""

import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from typing import IO

from mk_sunat.errors import SourceChanged

# The size caps are about four times the files measured on 2026-12-01.
_MAX_RUC_BYTES = 6_400_000_000
_MAX_ANEXO_BYTES = 200_000_000
_MAX_LINE_BYTES = 1024  # the newline included
# The real files unpack about 4 to 1; a far higher ratio would make a small download cost minutes.
_MAX_COMPRESSION_RATIO = 20
# The real files have fewer than 10 rows with a bad RUC; many more means damage.
_MAX_SKIPPED_ROWS = 100
_ENCODING = "cp1252"
_COMPRESSIONS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_ENCRYPTED_FLAG = 0x1
# What zipfile and zlib raise on a damaged or truncated archive.
_DAMAGE = (
    zipfile.BadZipFile,
    zlib.error,
    EOFError,
    ValueError,
    OverflowError,
    NotImplementedError,
)
_CABECERA_RUC = (
    "RUC|NOMBRE O RAZÓN SOCIAL|ESTADO DEL CONTRIBUYENTE|CONDICIÓN DE DOMICILIO|"
    "UBIGEO|TIPO DE VÍA|NOMBRE DE VÍA|CÓDIGO DE ZONA|TIPO DE ZONA|NÚMERO|INTERIOR|"
    "LOTE|DEPARTAMENTO|MANZANA|KILÓMETRO|"
)
# Not the RUC file's column order.
_CABECERA_ANEXO = (
    "RUC|UBIGEO|TIPO DE VÍA|NOMBRE DE VÍA|CÓDIGO DE ZONA|TIPO DE ZONA|NÚMERO|"
    "KILÓMETRO|INTERIOR|LOTE|DEPARTAMENTO|MANZANA|"
)


@dataclass(frozen=True, slots=True)
class Contribuyente:
    """One row of the RUC padrón. An empty value is ``""``."""

    ruc: str
    razon_social: str
    estado: str
    condicion: str
    ubigeo: str
    tipo_via: str
    nombre_via: str
    codigo_zona: str
    tipo_zona: str
    numero: str
    interior: str
    lote: str
    departamento: str
    manzana: str
    kilometro: str


@dataclass(frozen=True, slots=True)
class LocalAnexo:
    """One branch from the anexo padrón. An empty value is ``""``."""

    ruc: str
    ubigeo: str
    tipo_via: str
    nombre_via: str
    codigo_zona: str
    tipo_zona: str
    numero: str
    kilometro: str
    interior: str
    lote: str
    departamento: str
    manzana: str


def leer_padron_ruc(archivo: IO[bytes]) -> Iterator[Contribuyente]:
    """Yield the rows of ``padron_reducido_ruc.zip``.

    It blocks, so run it off the event loop. A damaged file may fail only after the
    last row: keep the new rows only when the iterator ends without an error.

    Raises:
        SourceChanged: The file doesn't have the known layout, or breaks a limit.
    """
    for campos in _leer_filas(archivo, _CABECERA_RUC, _MAX_RUC_BYTES):
        yield Contribuyente(*campos)


def leer_padron_anexo(archivo: IO[bytes]) -> Iterator[LocalAnexo]:
    """Yield the rows of ``padron_reducido_local_anexo.zip``, several per RUC.

    It blocks and fails the same way as :func:`leer_padron_ruc`.

    Raises:
        SourceChanged: The file doesn't have the known layout, or breaks a limit.
    """
    for campos in _leer_filas(archivo, _CABECERA_ANEXO, _MAX_ANEXO_BYTES):
        yield LocalAnexo(*campos)


def _leer_filas(
    archivo: IO[bytes], cabecera: str, max_bytes: int
) -> Iterator[list[str]]:
    try:
        yield from _leer_zip(archivo, cabecera, max_bytes)
    except _DAMAGE:
        pass
    else:
        return
    # Raised outside the except: the original error can quote the file's content.
    raise SourceChanged("padrón: the zip is damaged or unsupported")


def _leer_zip(archivo: IO[bytes], cabecera: str, max_bytes: int) -> Iterator[list[str]]:
    with zipfile.ZipFile(archivo) as comprimido:
        miembros = comprimido.infolist()
        if len(miembros) != 1:
            raise SourceChanged("padrón: the zip must hold exactly one file")
        miembro = miembros[0]
        if miembro.flag_bits & _ENCRYPTED_FLAG:
            raise SourceChanged("padrón: the file is encrypted")
        if miembro.compress_type not in _COMPRESSIONS:
            raise SourceChanged("padrón: the zip is damaged or unsupported")
        if miembro.file_size > max_bytes:
            raise SourceChanged("padrón: the file is too large")
        if miembro.file_size > _MAX_COMPRESSION_RATIO * max(miembro.compress_size, 1):
            raise SourceChanged("padrón: the file is compressed too much")
        with comprimido.open(miembro) as texto:
            yield from _leer_texto(texto, cabecera, max_bytes)


def _leer_texto(texto: IO[bytes], cabecera: str, max_bytes: int) -> Iterator[list[str]]:
    lineas = _leer_lineas(texto, max_bytes)
    primera = next(lineas, None)
    if primera is None:
        raise SourceChanged("padrón: the file is empty")
    if primera.strip() != cabecera:
        raise SourceChanged("padrón: unexpected header")
    columnas = cabecera.count("|")
    omitidas = 0
    for linea in lineas:
        campos = _separar(linea, columnas)
        ruc = campos[0]
        if len(ruc) == 11 and ruc.isascii() and ruc.isdigit():
            yield campos
            continue
        omitidas += 1
        if omitidas > _MAX_SKIPPED_ROWS:
            raise SourceChanged("padrón: too many rows without a RUC")


def _leer_lineas(texto: IO[bytes], max_bytes: int) -> Iterator[str]:
    leidos = 0
    # One byte over the limit tells a long line apart without reading all of it.
    while linea := texto.readline(_MAX_LINE_BYTES + 1):
        leidos += len(linea)
        if len(linea) > _MAX_LINE_BYTES:
            raise SourceChanged("padrón: a line is too long")
        # zipfile stops at the declared size, checked above; this doesn't rely on it.
        if leidos > max_bytes:
            raise SourceChanged("padrón: the file is too large")
        # shortcut: a very few real lines are UTF-8, and their non-ASCII letters come out
        # garbled. The whole file is read as cp1252, which is what it mostly is.
        yield linea.removesuffix(b"\n").decode(_ENCODING, errors="replace")


def _separar(linea: str, columnas: int) -> list[str]:
    if not linea.endswith("|"):
        raise SourceChanged("padrón: a line doesn't end in the delimiter")
    campos = linea[:-1].split("|")
    # A few real values hold "\|". Only a line with extra fields is rejoined.
    posicion = 0
    while len(campos) > columnas and posicion < len(campos) - 1:
        if campos[posicion].endswith("\\"):
            unido = f"{campos[posicion][:-1]}|{campos[posicion + 1]}"
            campos[posicion : posicion + 2] = [unido]
        else:
            posicion += 1
    if len(campos) != columnas:
        raise SourceChanged("padrón: a line has the wrong number of fields")
    limpios = (campo.strip() for campo in campos)
    return ["" if campo == "-" else campo for campo in limpios]


def componer_direccion(fila: Contribuyente | LocalAnexo) -> str:
    """Join a row's address columns into one line, without district or ubigeo."""
    partes = (
        _unir(fila.tipo_via, fila.nombre_via),
        _etiquetar("NRO.", fila.numero),
        _etiquetar("KM.", fila.kilometro),
        _etiquetar("MZ.", fila.manzana),
        _etiquetar("LOTE", fila.lote),
        _etiquetar("DPTO.", fila.departamento),
        _etiquetar("INT.", fila.interior),
        _unir(fila.codigo_zona, fila.tipo_zona),
    )
    return _unir(*partes)


def _unir(*partes: str) -> str:
    return " ".join(parte for parte in partes if parte)


def _etiquetar(etiqueta: str, valor: str) -> str:
    return f"{etiqueta} {valor}" if valor else ""
