"""Step 3: the document types."""

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from mk_sunat.errors import InvalidKey
from mk_sunat.types import DocFile, DocKey, Fetched, FileKind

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


@pytest.mark.parametrize(
    ("model", "field"),
    [
        (make_key(), "serie"),
        (make_file(), "filename"),
        (make_fetched(), "credits_left"),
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
