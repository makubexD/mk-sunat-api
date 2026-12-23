"""Plan sire step 5: the package version and its public surface."""

from importlib.metadata import version

import pytest

import mk_sunat

EXPORTED = (
    "AuthFailed",
    "Contribuyente",
    "DocFile",
    "DocKey",
    "Establishment",
    "ExchangeRate",
    "Fetched",
    "FileKind",
    "InvalidKey",
    "InvalidRuc",
    "LocalAnexo",
    "NotDownloadable",
    "NotFound",
    "PadronMatch",
    "PadronSource",
    "ProviderUnavailable",
    "QuotaExhausted",
    "RegisterEntry",
    "SourceChanged",
    "SunatConfig",
    "SunatError",
    "Taxpayer",
    "Validation",
    "__version__",
    "exchange_rate",
    "fetch_document",
    "leer_padron_anexo",
    "leer_padron_ruc",
    "list_register",
    "lookup_ruc",
    "validate_document",
)


def test_version_is_declared() -> None:
    """Plan sire step 5: the package declares version 0.4.0."""
    assert mk_sunat.__version__ == "0.4.0"


def test_installed_metadata_matches() -> None:
    """Plan sire step 5: the installed version, read from __version__, is 0.4.0."""
    assert version("mk-sunat-api") == "0.4.0"


def test_all_lists_the_public_surface() -> None:
    """Plan sire step 5: __all__ names exactly the public surface."""
    assert sorted(mk_sunat.__all__) == sorted(EXPORTED)


@pytest.mark.parametrize("name", EXPORTED)
def test_exported_name_imports(name: str) -> None:
    """Plan sire step 5: every exported name imports from mk_sunat."""
    assert hasattr(mk_sunat, name)
