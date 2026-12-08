"""Plan sire step 3: reading the exported proposal. All data is synthetic."""

import io
import zipfile
from datetime import date
from decimal import Decimal

import pytest

from mk_sunat import sire_txt
from mk_sunat.errors import SourceChanged
from mk_sunat.sire_txt import Register, leer_propuesta

RUC = "20000000001"
OTHER_RUC = "20000000028"
PERIOD = "202607"


def header(register: Register) -> list[str]:
    width = {"ventas": 40, "compras": 41}[register]
    labels = [f"Columna {index}" for index in range(width)]
    common = {0: "Ruc", 2: "Periodo", 4: "Fecha de emisión", 6: "Tipo CP/Doc."}
    used = {
        "ventas": {
            7: "Serie del CDP",
            8: "Nro CP o Doc. Nro Inicial (Rango)",
            9: "Nro Final (Rango)",
            10: "Tipo Doc Identidad",
            11: "Nro Doc Identidad",
            12: "Apellidos Nombres/ Razón Social",
            14: "BI Gravada",
            15: "Dscto BI",
            16: "IGV / IPM",
            17: "Dscto IGV / IPM",
            25: "Total CP",
            26: "Moneda",
        },
        "compras": {
            7: "Serie del CDP",
            9: "Nro CP o Doc. Nro Inicial (Rango)",
            10: "Nro Final (Rango)",
            11: "Tipo Doc Identidad",
            12: "Nro Doc Identidad",
            13: "Apellidos Nombres/ Razón Social",
            14: "BI Gravado DG",
            15: "IGV / IPM DG",
            16: "BI Gravado DGNG",
            17: "IGV / IPM DGNG",
            18: "BI Gravado DNG",
            19: "IGV / IPM DNG",
            24: "Total CP",
            25: "Moneda",
        },
    }
    for index, label in (common | used[register]).items():
        labels[index] = label
    return labels


def sale(**changes: str) -> str:
    values = {
        "ruc": RUC,
        "periodo": PERIOD,
        "fecha": "01/07/2026",
        "tipo": "01",
        "serie": "F001",
        "numero": "7",
        "final": "",
        "tipo_documento": "6",
        "documento": OTHER_RUC,
        "nombre": "Cliente Ejemplo",
        "base": "100.00",
        "dscto_base": "0",
        "igv": "18.00",
        "dscto_igv": "0",
        "total": "118.00",
        "moneda": "PEN",
    } | changes
    fields = [""] * 40
    positions = {
        "ruc": 0,
        "periodo": 2,
        "fecha": 4,
        "tipo": 6,
        "serie": 7,
        "numero": 8,
        "final": 9,
        "tipo_documento": 10,
        "documento": 11,
        "nombre": 12,
        "base": 14,
        "dscto_base": 15,
        "igv": 16,
        "dscto_igv": 17,
        "total": 25,
        "moneda": 26,
    }
    for name, index in positions.items():
        fields[index] = values[name]
    return "|".join(fields)


def purchase(documento: str = OTHER_RUC) -> str:
    fields = [""] * 41
    values = {
        0: RUC,
        2: PERIOD,
        4: "15/07/2026",
        6: "01",
        7: "F001",
        9: "00000012",
        11: "6",
        12: documento,
        13: "Proveedor Ejemplo",
        14: "100",
        15: "18",
        16: "50",
        17: "9",
        18: "10",
        19: "1.8",
        24: "188.8",
        25: "PEN",
    }
    for index, value in values.items():
        fields[index] = value
    return "|".join(fields)


def zipped(data: bytes, *names: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in names or ("propuesta.txt",):
            archive.writestr(name, data)
    return buffer.getvalue()


def text(register: Register, *rows: str) -> bytes:
    return "\n".join(["|".join(header(register)), *rows]).encode()


def read(register: Register, *rows: str) -> list[sire_txt.RegisterEntry]:
    return leer_propuesta(zipped(text(register, *rows)), register, RUC, PERIOD)


def test_reads_a_sale() -> None:
    """Plan sire step 3: a factura in ventas is one entry issued by the taxpayer."""
    [entry] = read("ventas", sale())

    assert (entry.ruc_emisor, entry.modo) == (RUC, "emitido")
    assert (entry.tipo, entry.serie, entry.numero) == ("01", "F001", "7")
    assert (entry.numero_final, entry.tipo_doc_contraparte) == ("", "6")
    assert entry.fecha_emision == date(2026, 7, 1)
    assert (entry.base, entry.igv, entry.total) == (
        Decimal(100),
        Decimal(18),
        Decimal(118),
    )
    assert entry.ruc_contraparte == OTHER_RUC
    assert entry.razon_social_contraparte == "Cliente Ejemplo"


def test_credit_note_adds_the_negative_discounts() -> None:
    """Plan sire step 3: a credit note's base and IGV include the discount columns."""
    row = sale(
        tipo="07",
        base="0",
        dscto_base="-100",
        igv="0",
        dscto_igv="-18",
        total="-118",
    )
    [entry] = read("ventas", row)

    assert (entry.base, entry.igv, entry.total) == (
        Decimal(-100),
        Decimal(-18),
        Decimal(-118),
    )


def test_reads_a_purchase() -> None:
    """Plan sire step 3: a purchase sums its three base and IGV pairs."""
    [entry] = read("compras", purchase())

    assert (entry.ruc_emisor, entry.modo) == (OTHER_RUC, "recibido")
    assert entry.numero == "00000012"
    assert (entry.base, entry.igv) == (Decimal(160), Decimal("28.8"))
    assert entry.total == Decimal("188.8")


def test_foreign_currency_keeps_the_file_amounts() -> None:
    """Plan sire step 3: a USD row keeps the amounts the register shows."""
    [entry] = read("ventas", sale(moneda="USD"))

    assert (entry.moneda, entry.total) == ("USD", Decimal(118))


def test_two_boms_and_crlf() -> None:
    """Plan sire step 3: two byte order marks and CRLF line ends are accepted."""
    data = "\r\n".join(["|".join(header("ventas")), sale(), ""])
    content = zipped(("﻿﻿" + data).encode())

    assert len(leer_propuesta(content, "ventas", RUC, PERIOD)) == 1


@pytest.mark.parametrize("register", ["ventas", "compras"])
def test_header_only_is_empty(register: Register) -> None:
    """Plan sire step 3: a header with no rows is an empty register."""
    assert read(register) == []


def test_sale_to_a_dni() -> None:
    """Plan sire step 3: a boleta's DNI is the counterparty document."""
    row = sale(tipo="03", serie="B001", tipo_documento="1", documento="00000001")
    [entry] = read("ventas", row)

    assert (entry.tipo_doc_contraparte, entry.ruc_contraparte) == ("1", "00000001")


def test_sale_without_a_customer() -> None:
    """Plan sire step 3: a dash means there is no counterparty."""
    row = sale(tipo="03", tipo_documento="-", documento="-", nombre="-")
    [entry] = read("ventas", row)

    assert (entry.tipo_doc_contraparte, entry.ruc_contraparte) == ("", "")
    assert entry.razon_social_contraparte == ""


def test_range_of_one() -> None:
    """Plan sire step 3: a range that ends where it starts is one document."""
    assert len(read("ventas", sale(final="7"))) == 1


def test_range_is_one_entry() -> None:
    """Plan sire step 6: a range of documents is returned with both ends."""
    [entry] = read("ventas", sale(numero="1", final="5"))

    assert (entry.numero, entry.numero_final) == ("1", "5")


def test_rows_of_any_tipo_are_returned() -> None:
    """Plan sire step 6: tipos and series no DocKey takes come back as written."""
    entries = read(
        "ventas",
        sale(tipo="14", serie="S001"),
        sale(tipo="12", serie="001"),
        sale(),
    )

    assert [(entry.tipo, entry.serie) for entry in entries] == [
        ("14", "S001"),
        ("12", "001"),
        ("01", "F001"),
    ]


def test_numero_with_letters_is_returned() -> None:
    """Plan sire step 6: numero is text, not converted."""
    [entry] = read("ventas", sale(numero="A1"))

    assert entry.numero == "A1"


def test_purchase_from_a_supplier_without_a_ruc() -> None:
    """Plan sire step 6: the supplier's document is the issuer, RUC or not."""
    [entry] = read("compras", purchase(documento="00000001"))

    assert entry.ruc_emisor == "00000001"


def test_moved_document_type_column() -> None:
    """Plan sire step 6: the document type column is checked in the header."""
    labels = header("ventas")
    labels[10] = "Columna 10"
    content = zipped("\n".join(["|".join(labels), sale()]).encode())

    with pytest.raises(SourceChanged, match="column 11"):
        leer_propuesta(content, "ventas", RUC, PERIOD)


@pytest.mark.parametrize(
    "row",
    [
        sale(ruc=OTHER_RUC),
        sale(periodo="202606"),
        sale(total="NaN"),
        sale(base="1e5"),
        sale(igv="abc"),
        sale(nombre="Cliente | Ejemplo"),
        f"{RUC}||{PERIOD}",
        sale(fecha="2026-07-01"),
        sale(fecha="31/02/2026"),
    ],
    ids=[
        "other RUC",
        "other period",
        "NaN",
        "exponent",
        "letters",
        "pipe in a name",
        "short row",
        "ISO date",
        "impossible date",
    ],
)
def test_bad_row(row: str) -> None:
    """Plan sire step 3: a row that isn't the expected layout is refused."""
    with pytest.raises(SourceChanged):
        read("ventas", row)


def test_swapped_header_columns() -> None:
    """Plan sire step 3: a moved column is refused, not read as another amount."""
    labels = header("ventas")
    labels[14], labels[16] = labels[16], labels[14]
    content = zipped("\n".join(["|".join(labels), sale()]).encode())

    with pytest.raises(SourceChanged, match="column 15"):
        leer_propuesta(content, "ventas", RUC, PERIOD)


@pytest.mark.parametrize(
    "content",
    [
        b"not a zip",
        zipped(b"x", "a.txt", "b.txt"),
        zipped(b"x", "a.csv"),
        zipped(b"\xff\xfe\xfa"),
        zipped(b""),
    ],
    ids=["not a zip", "two members", "a csv", "not UTF-8", "empty file"],
)
def test_bad_file(content: bytes) -> None:
    """Plan sire step 3: anything but one readable text file is refused."""
    with pytest.raises(SourceChanged):
        leer_propuesta(content, "ventas", RUC, PERIOD)


def test_oversize_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plan sire step 3: a text above the size cap is refused."""
    monkeypatch.setattr(sire_txt, "_MAX_TXT_BYTES", 100)

    with pytest.raises(SourceChanged):
        read("ventas", sale())


def test_message_holds_no_row_data() -> None:
    """Plan sire step 3: a refusal quotes nothing from the file."""
    with pytest.raises(SourceChanged) as caught:
        read("ventas", sale(total="Cliente Ejemplo"))

    assert "Ejemplo" not in str(caught.value)
    assert caught.value.__cause__ is None


@pytest.mark.parametrize("limit", ["_MAX_LINES", "_MAX_LINE_CHARS"])
def test_too_many_or_too_long_lines(
    monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """Plan sire step 3: the line count and the line length are capped."""
    monkeypatch.setattr(sire_txt, limit, 1)

    with pytest.raises(SourceChanged, match="size limit"):
        read("ventas", sale(), sale())
