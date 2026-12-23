"""Python library for SUNAT, Peru's tax authority."""

from mk_sunat.config import SunatConfig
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
from mk_sunat.exchange import exchange_rate
from mk_sunat.fetch import fetch_document
from mk_sunat.lookup import PadronMatch, PadronSource, lookup_ruc
from mk_sunat.padron import (
    Contribuyente,
    LocalAnexo,
    leer_padron_anexo,
    leer_padron_ruc,
)
from mk_sunat.sire import list_register
from mk_sunat.types import (
    DocFile,
    DocKey,
    Establishment,
    ExchangeRate,
    Fetched,
    FileKind,
    RegisterEntry,
    Taxpayer,
    Validation,
)
from mk_sunat.validate import validate_document

__version__ = "0.4.0"

__all__ = [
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
]
