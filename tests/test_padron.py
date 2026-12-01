"""Steps 4 to 6 (ruc): reading SUNAT's padrón zips, built here with synthetic rows."""

import io
import zipfile

import pytest

from mk_sunat import padron
from mk_sunat.errors import SourceChanged
from mk_sunat.padron import (
    Contribuyente,
    LocalAnexo,
    componer_direccion,
    leer_padron_anexo,
    leer_padron_ruc,
)

CABECERA_RUC = (
    "RUC|NOMBRE O RAZÓN SOCIAL|ESTADO DEL CONTRIBUYENTE|CONDICIÓN DE DOMICILIO|"
    "UBIGEO|TIPO DE VÍA|NOMBRE DE VÍA|CÓDIGO DE ZONA|TIPO DE ZONA|NÚMERO|INTERIOR|"
    "LOTE|DEPARTAMENTO|MANZANA|KILÓMETRO|"
)
# The real anexo header starts with a space.
CABECERA_ANEXO = (
    " RUC|UBIGEO|TIPO DE VÍA|NOMBRE DE VÍA|CÓDIGO DE ZONA|TIPO DE ZONA|NÚMERO|"
    "KILÓMETRO|INTERIOR|LOTE|DEPARTAMENTO|MANZANA|"
)
SECRET = "EJEMPLO ÑANDÚ S.A.C."


def fila_ruc(ruc: str = "20000000001", nombre: str = SECRET) -> str:
    return f"{ruc}|{nombre}|ACTIVO|HABIDO|" + "-|" * 11


def make_zip(*members: tuple[str, bytes], compression: int = 8) -> io.BytesIO:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archivo:
        for name, data in members:
            archivo.writestr(name, data)
    buffer.seek(0)
    return buffer


def make_padron(*lines: str, header: str = CABECERA_RUC) -> io.BytesIO:
    text = "".join(f"{line}\n" for line in (header, *lines))
    return make_zip(("padron.txt", text.encode("cp1252")))


def read_ruc(archivo: io.BytesIO) -> list[Contribuyente]:
    return list(leer_padron_ruc(archivo))


def test_ruc_rows_are_read_in_order() -> None:
    """Step 4: two rows give two Contribuyente with their letters intact."""
    rows = read_ruc(make_padron(fila_ruc(), fila_ruc("20000000010", "EJEMPLO DOS")))
    assert [(row.ruc, row.razon_social) for row in rows] == [
        ("20000000001", SECRET),
        ("20000000010", "EJEMPLO DOS"),
    ]
    assert (rows[0].estado, rows[0].condicion) == ("ACTIVO", "HABIDO")


def test_each_column_lands_in_its_field() -> None:
    """Step 4: the fields follow the file's column order."""
    line = "20000000001|" + "|".join(f"v{n}" for n in range(1, 15)) + "|"
    row = read_ruc(make_padron(line))[0]
    assert (row.ubigeo, row.tipo_via, row.nombre_via) == ("v4", "v5", "v6")
    assert (row.codigo_zona, row.tipo_zona, row.numero) == ("v7", "v8", "v9")
    assert (row.interior, row.lote, row.departamento) == ("v10", "v11", "v12")
    assert (row.manzana, row.kilometro) == ("v13", "v14")


def test_windows_1252_bytes_are_decoded() -> None:
    """Step 4: 0x96 is an en dash, and an undefined byte is replaced."""
    line = fila_ruc(nombre="A_B_C").encode("cp1252")
    line = line.replace(b"A_B_C", b"A\x96B\x81C")
    text = CABECERA_RUC.encode("cp1252") + b"\n" + line + b"\n"
    row = read_ruc(make_zip(("padron.txt", text)))[0]
    assert row.razon_social == "A–B�C"


def test_dash_is_empty_and_padding_is_stripped() -> None:
    """Step 4: "-" becomes "" and values are stripped."""
    row = read_ruc(make_padron(fila_ruc(nombre="  EJEMPLO-UNO  ")))[0]
    assert row.razon_social == "EJEMPLO-UNO"
    assert row.ubigeo == ""
    assert row.kilometro == ""


@pytest.mark.parametrize(
    ("name", "expected"),
    [("A\\|B", "A|B"), ("A\\|", "A|"), ("A\\|\\|B", "A||B")],
)
def test_extra_fields_are_rejoined_at_a_backslash(name: str, expected: str) -> None:
    """Step 4: a "\\|" in a line with too many fields is a "|" in the value."""
    row = read_ruc(make_padron(fila_ruc(nombre=name)))[0]
    assert (row.razon_social, row.estado) == (expected, "ACTIVO")


def test_backslash_in_a_complete_line_is_kept() -> None:
    """Step 4: a line with the right field count is never rejoined."""
    row = read_ruc(make_padron(fila_ruc(nombre="EJEMPLO\\")))[0]
    assert (row.razon_social, row.estado) == ("EJEMPLO\\", "ACTIVO")


@pytest.mark.parametrize(
    "line",
    [
        fila_ruc(nombre="A|B"),  # an extra field with no backslash
        fila_ruc().removesuffix("-|"),  # one field short
        fila_ruc().removesuffix("|"),  # no final delimiter
        fila_ruc() + "\r",  # CRLF ending
    ],
)
def test_a_wrong_line_is_refused(line: str) -> None:
    """Step 4: a wrong field count or line end raises SourceChanged."""
    with pytest.raises(SourceChanged, match="line") as caught:
        read_ruc(make_padron(line))
    assert "EJEMPLO" not in str(caught.value)


# "²" passes str.isdigit(), so only the ASCII check refuses it.
@pytest.mark.parametrize("ruc", ["EJEMPLOMALO", "2000000000", "2000000000²"])
def test_a_row_without_a_ruc_is_skipped(ruc: str) -> None:
    """Step 4: a first field that isn't 11 ASCII digits is skipped."""
    rows = read_ruc(make_padron(fila_ruc(ruc), fila_ruc()))
    assert [row.ruc for row in rows] == ["20000000001"]


def test_the_check_digit_is_not_checked() -> None:
    """Step 4: the file is the source, so a wrong check digit is kept."""
    assert read_ruc(make_padron(fila_ruc("20000000002")))[0].ruc == "20000000002"


def test_too_many_skipped_rows_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Step 4: more skipped rows than the limit means a damaged file."""
    monkeypatch.setattr(padron, "_MAX_SKIPPED_ROWS", 1)
    with pytest.raises(SourceChanged, match="without a RUC"):
        read_ruc(make_padron(fila_ruc("X"), fila_ruc("Y")))


@pytest.mark.parametrize(
    ("archivo", "message"),
    [
        (io.BytesIO(b"not a zip"), "damaged"),
        (make_zip(), "exactly one"),
        (make_zip(("a.txt", b"a"), ("b.txt", b"b")), "exactly one"),
        (make_zip(("padron.txt", b"")), "empty"),
        (make_zip(("padron.txt", b"RUC|OTRO|\n")), "header"),
        (make_zip(("padron.txt", b"a"), compression=zipfile.ZIP_BZIP2), "unsupported"),
    ],
)
def test_a_wrong_archive_is_refused(archivo: io.BytesIO, message: str) -> None:
    """Step 4: a bad zip, member or header raises SourceChanged."""
    with pytest.raises(SourceChanged, match=message):
        read_ruc(archivo)


def test_an_encrypted_member_is_refused() -> None:
    """Step 4: an encrypted member raises SourceChanged."""
    data = bytearray(make_padron(fila_ruc()).getvalue())
    # The flag bits sit 8 bytes into the central directory entry.
    data[data.index(b"PK\x01\x02") + 8] |= 1
    with pytest.raises(SourceChanged, match="encrypted"):
        read_ruc(io.BytesIO(bytes(data)))


@pytest.mark.parametrize(
    ("limit", "value", "message"),
    [
        ("_MAX_RUC_BYTES", 50, "too large"),
        ("_MAX_LINE_BYTES", 40, "too long"),
    ],
)
def test_a_broken_limit_is_refused(
    monkeypatch: pytest.MonkeyPatch, limit: str, value: int, message: str
) -> None:
    """Step 4: the size and line limits raise SourceChanged."""
    monkeypatch.setattr(padron, limit, value)
    with pytest.raises(SourceChanged, match=message):
        read_ruc(make_padron(fila_ruc()))


def test_a_too_compressed_member_is_refused() -> None:
    """Review: a small download can't make the reader unpack far more than itself."""
    archivo = make_zip(("padron.txt", b"0" * 100_000))

    with pytest.raises(SourceChanged, match="compressed too much"):
        read_ruc(archivo)


def test_a_bad_crc_raises_while_iterating() -> None:
    """Step 4: corrupt data ends in an error, never in a silently short result."""
    text = f"{CABECERA_RUC}\n{fila_ruc()}\n".encode("cp1252")
    stored = make_zip(("padron.txt", text), compression=zipfile.ZIP_STORED)
    data = stored.getvalue().replace(b"ACTIVO", b"ACTIVA")
    with pytest.raises(SourceChanged, match="damaged") as caught:
        read_ruc(io.BytesIO(data))
    assert caught.value.__context__ is None
    assert caught.value.__cause__ is None


@pytest.mark.parametrize("keep", [0.3, 0.9])
def test_a_truncated_zip_is_refused(keep: float) -> None:
    """Step 4: a download cut short raises SourceChanged."""
    data = make_padron(*[fila_ruc()] * 50).getvalue()
    with pytest.raises(SourceChanged, match="damaged"):
        read_ruc(io.BytesIO(data[: int(len(data) * keep)]))


def read_anexo(*lines: str) -> list[LocalAnexo]:
    return list(leer_padron_anexo(make_padron(*lines, header=CABECERA_ANEXO)))


def fila_anexo(ruc: str = "20000000001") -> str:
    return f"{ruc}|" + "|".join(f"v{n}" for n in range(1, 12)) + "|"


def test_anexo_rows_of_one_ruc_are_all_read() -> None:
    """Step 5: two rows of the same RUC give two LocalAnexo."""
    rows = read_anexo(fila_anexo(), fila_anexo())
    assert [row.ruc for row in rows] == ["20000000001", "20000000001"]


def test_anexo_columns_land_in_their_fields() -> None:
    """Step 5: the anexo file has its own column order."""
    row = read_anexo(fila_anexo())[0]
    assert (row.ubigeo, row.tipo_via, row.nombre_via) == ("v1", "v2", "v3")
    assert (row.codigo_zona, row.tipo_zona, row.numero) == ("v4", "v5", "v6")
    assert (row.kilometro, row.interior, row.lote) == ("v7", "v8", "v9")
    assert (row.departamento, row.manzana) == ("v10", "v11")


def test_anexo_dash_is_empty() -> None:
    """Step 5: "-" becomes ""."""
    row = read_anexo("20000000001|150101|" + "-|" * 10)[0]
    assert (row.ubigeo, row.tipo_via, row.manzana) == ("150101", "", "")


def test_anexo_refuses_the_ruc_header() -> None:
    """Step 5: the RUC file's header raises SourceChanged."""
    with pytest.raises(SourceChanged, match="header"):
        list(leer_padron_anexo(make_padron(fila_ruc())))


def test_anexo_wrong_field_count_is_refused() -> None:
    """Step 5: a wrong field count raises SourceChanged."""
    with pytest.raises(SourceChanged, match="number of fields"):
        read_anexo(fila_anexo().removesuffix("v11|"))


def test_anexo_row_without_a_ruc_is_skipped() -> None:
    """Step 5: a row with a bad RUC is skipped."""
    assert len(read_anexo(fila_anexo("EJEMPLOMALO"), fila_anexo())) == 1


def test_anexo_has_its_own_size_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Step 5: the anexo file's size cap raises SourceChanged."""
    monkeypatch.setattr(padron, "_MAX_ANEXO_BYTES", 50)
    with pytest.raises(SourceChanged, match="too large"):
        read_anexo(fila_anexo())


def make_local(**valores: str) -> LocalAnexo:
    vacio = dict.fromkeys(LocalAnexo.__slots__, "")
    return LocalAnexo(**(vacio | valores))


def test_a_full_address_keeps_the_part_order() -> None:
    """Step 6: every part appears, in the plan's order."""
    local = make_local(
        tipo_via="AV.",
        nombre_via="EJEMPLO",
        numero="100",
        kilometro="2",
        manzana="B",
        lote="3",
        departamento="401",
        interior="5",
        codigo_zona="URB.",
        tipo_zona="MODELO",
        ubigeo="150101",
    )
    assert componer_direccion(local) == (
        "AV. EJEMPLO NRO. 100 KM. 2 MZ. B LOTE 3 DPTO. 401 INT. 5 URB. MODELO"
    )


@pytest.mark.parametrize(
    ("valores", "expected"),
    [
        ({}, ""),
        (
            {"tipo_via": "AV.", "nombre_via": "EJEMPLO", "numero": "100"},
            "AV. EJEMPLO NRO. 100",
        ),
        ({"tipo_zona": "MODELO"}, "MODELO"),
        ({"nombre_via": "EJEMPLO", "codigo_zona": "URB."}, "EJEMPLO URB."),
    ],
)
def test_empty_parts_leave_no_gap(valores: dict[str, str], expected: str) -> None:
    """Step 6: empty values add no label and no extra space."""
    assert componer_direccion(make_local(**valores)) == expected


def test_a_taxpayer_row_has_the_same_address() -> None:
    """Step 6: a Contribuyente composes its address the same way."""
    line = fila_ruc().replace("HABIDO|-|-|-|", "HABIDO|-|JR.|EJEMPLO|")
    assert componer_direccion(read_ruc(make_padron(line))[0]) == "JR. EJEMPLO"
