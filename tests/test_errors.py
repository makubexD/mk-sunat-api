"""Step 2: the error hierarchy."""

from typing import Any, cast

import pytest

from mk_sunat.errors import (
    AuthFailed,
    InvalidKey,
    InvalidRuc,
    NotDownloadable,
    NotFound,
    ProviderUnavailable,
    QuotaExhausted,
    SourceChanged,
    SunatError,
)

SUBCLASSES: list[type[SunatError]] = [
    InvalidKey,
    InvalidRuc,
    NotDownloadable,
    NotFound,
    ProviderUnavailable,
    QuotaExhausted,
    AuthFailed,
    SourceChanged,
]


class PaidFile:
    """Stand-in for DocFile with a recognisable repr."""

    def __repr__(self) -> str:
        return "PaidFile(filename='ejemplo-paid.pdf', content=b'secret-bytes')"


@pytest.mark.parametrize("error_class", SUBCLASSES)
def test_subclass_defaults(error_class: type[SunatError]) -> None:
    """Step 2: each subclass is a SunatError that billed nothing by default."""
    error = error_class()

    assert isinstance(error, SunatError)
    assert error.may_have_billed is False
    assert error.paid_files == ()


@pytest.mark.parametrize("error_class", [SunatError, *SUBCLASSES])
def test_billing_values_are_kept(error_class: type[SunatError]) -> None:
    """Step 2: may_have_billed and paid_files are kept as attributes."""
    paid = cast(Any, (PaidFile(),))

    error = error_class("fallo", may_have_billed=True, paid_files=paid)

    assert error.may_have_billed is True
    assert error.paid_files == paid


def test_not_downloadable_is_an_invalid_key() -> None:
    """Step 8: callers that catch InvalidKey still catch NotDownloadable."""
    assert issubclass(NotDownloadable, InvalidKey)
    assert issubclass(NotDownloadable, SunatError)


def test_retry_after() -> None:
    """Step 2: ProviderUnavailable carries an optional retry_after."""
    assert ProviderUnavailable().retry_after is None
    assert ProviderUnavailable(retry_after=30).retry_after == 30


@pytest.mark.parametrize("error_class", [SunatError, *SUBCLASSES])
def test_str_is_the_message_only(error_class: type[SunatError]) -> None:
    """Step 2: str() shows neither a paid file's name nor its bytes."""
    error = error_class("fallo", paid_files=cast(Any, (PaidFile(),)))

    assert str(error) == "fallo"
