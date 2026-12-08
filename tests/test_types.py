"""Step 3: the document types."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from mk_sunat.errors import InvalidKey
from mk_sunat.types import (
    DocFile,
    DocKey,
    Establishment,
    Fetched,
    FileKind,
    RegisterEntry,
    Taxpayer,
)

FETCHED_AT = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
# Eleven fullwidth digits: str.isdigit() accepts them, a RUC must not.
NON_ASCII_RUC = "２００００００００００１"


def make_key(**changes: Any) -> DocKey:
    fields: dict[str, Any] = {
        "ruc_emisor": "20000000001",
        "tipo": "01",
        "serie": "F001",
        "numero": 1,
        "modo": "recibido",
    }
    return DocKey(**(fields | changes))


def make_file() -> DocFile:
    return DocFile(
        kind=FileKind.pdf,
        filename="ejemplo.pdf",
        content=b"synthetic-bytes",
        sha256="0" * 64,
    )


def make_fetched(fetched_at: datetime = FETCHED_AT) -> Fetched:
    return Fetched(
        key=make_key(),
        files=(make_file(),),
        provider="perunio",
        fetched_at=fetched_at,
        credits_left=None,
    )


def test_file_kinds() -> None:
    """Step 3: the file kinds are pdf, xml and cdr."""
    assert [kind.value for kind in FileKind] == ["pdf", "xml", "cdr"]


@pytest.mark.parametrize("ruc", ["20000000001", "20000000010"])
def test_valid_ruc_is_accepted(ruc: str) -> None:
    """Step 3: a RUC with the right check digit is accepted."""
    assert make_key(ruc_emisor=ruc).ruc_emisor == ruc


@pytest.mark.parametrize(
    "ruc", ["20000000002", "2000000000", "2000000000a", NON_ASCII_RUC]
)
def test_invalid_ruc_is_refused(ruc: str) -> None:
    """Step 3: a bad RUC raises InvalidKey naming ruc_emisor."""
    with pytest.raises(InvalidKey, match="ruc_emisor"):
        make_key(ruc_emisor=ruc)


def test_serie_is_upper_cased() -> None:
    """Step 3: serie is upper-cased before it is checked."""
    assert make_key(serie="f001").serie == "F001"


@pytest.mark.parametrize("serie", ["F01", "F0011", "F-01", "ﬀ01"])
def test_invalid_serie_is_refused(serie: str) -> None:
    """Step 3: a bad serie raises InvalidKey naming serie."""
    with pytest.raises(InvalidKey, match="serie"):
        make_key(serie=serie)


@pytest.mark.parametrize(
    ("field", "value"), [("tipo", "02"), ("numero", 0), ("numero", 100_000_000)]
)
def test_invalid_tipo_or_numero_is_refused(field: str, value: object) -> None:
    """Step 3: a bad tipo or numero raises InvalidKey naming it."""
    with pytest.raises(InvalidKey, match=field):
        make_key(**{field: value})


def test_first_wrong_field_is_named() -> None:
    """Step 3: with several wrong fields, the first one is named."""
    with pytest.raises(InvalidKey, match="ruc_emisor"):
        make_key(ruc_emisor="20000000002", numero=0)


@pytest.mark.parametrize(("field", "value"), [("modo", "otro"), ("numero", "uno")])
def test_wrong_type_or_modo_is_a_validation_error(field: str, value: object) -> None:
    """Step 3: a wrong Python type or modo stays pydantic's ValidationError."""
    with pytest.raises(ValidationError, match=field):
        make_key(**{field: value})


def make_establishment() -> Establishment:
    return Establishment(
        codigo=None, tipo=None, direccion="AV. EJEMPLO NRO. 100", ubigeo=None
    )


def make_taxpayer(**changes: Any) -> Taxpayer:
    fields: dict[str, Any] = {
        "ruc": "20000000001",
        "razon_social": "EJEMPLO S.A.C.",
        "estado": "ACTIVO",
        "condicion": "HABIDO",
        "direccion_fiscal": "",
        "establishments": (),
        "source": "padron",
        "fetched_at": FETCHED_AT,
    }
    return Taxpayer(**(fields | changes))


@pytest.mark.parametrize(
    ("model", "field"),
    [
        (make_key(), "serie"),
        (make_file(), "filename"),
        (make_fetched(), "credits_left"),
        (make_establishment(), "direccion"),
        (make_taxpayer(), "estado"),
    ],
)
def test_models_are_frozen(model: BaseModel, field: str) -> None:
    """Step 3: assigning a field of any model raises."""
    with pytest.raises(ValidationError, match="frozen"):
        setattr(model, field, "otro")


def test_file_repr_hides_content() -> None:
    """Step 3: repr of a DocFile doesn't hold the content bytes."""
    assert "synthetic-bytes" not in repr(make_file())
    assert "synthetic-bytes" not in repr(make_fetched())


def test_naive_fetched_at_is_refused() -> None:
    """Step 3: fetched_at must be timezone-aware."""
    with pytest.raises(ValidationError, match="fetched_at"):
        make_fetched(datetime(2026, 1, 15, 12, 0))


def test_establishment_without_codigo_and_tipo() -> None:
    """Step 3 (ruc): an Establishment accepts no codigo and no tipo."""
    establishment = make_establishment()
    assert (establishment.codigo, establishment.tipo) == (None, None)


def test_taxpayer_without_establishments() -> None:
    """Step 3 (ruc): a Taxpayer may have no establishments."""
    assert make_taxpayer().establishments == ()


@pytest.mark.parametrize(
    ("field", "value"),
    [("fetched_at", datetime(2026, 1, 15, 12, 0)), ("source", "otro")],
)
def test_taxpayer_with_a_bad_field_is_refused(field: str, value: object) -> None:
    """Step 3 (ruc): a naive date or unknown source raises ValidationError."""
    with pytest.raises(ValidationError, match=field):
        make_taxpayer(**{field: value})


def test_register_entry_is_frozen() -> None:
    """Plan sire step 2: a RegisterEntry keeps its values and can't be changed."""
    entry = RegisterEntry(
        ruc_emisor="20000000001",
        tipo="01",
        serie="F001",
        numero="1",
        numero_final="",
        modo="emitido",
        fecha_emision=date(2026, 7, 1),
        moneda="PEN",
        base=Decimal(100),
        igv=Decimal(18),
        total=Decimal(118),
        tipo_doc_contraparte="6",
        ruc_contraparte="20000000028",
        razon_social_contraparte="Cliente Ejemplo",
    )
    assert entry.total == Decimal(118)
    with pytest.raises(ValidationError):
        entry.total = Decimal(0)
