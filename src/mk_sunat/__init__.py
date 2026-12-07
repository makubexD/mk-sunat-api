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
from mk_sunat.fetch import fetch_document
from mk_sunat.lookup import PadronMatch, PadronSource, lookup_ruc
from mk_sunat.padron import (
    Contribuyente,
    LocalAnexo,
    leer_padron_anexo,
    leer_padron_ruc,
)
from mk_sunat.types import (
    DocFile,
    DocKey,
    Establishment,
    Fetched,
    FileKind,
    Taxpayer,
)

__version__ = "0.2.1"

__all__ = [
    "AuthFailed",
    "Contribuyente",
    "DocFile",
    "DocKey",
    "Establishment",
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
    "SourceChanged",
    "SunatConfig",
    "SunatError",
    "Taxpayer",
    "__version__",
    "fetch_document",
    "leer_padron_anexo",
    "leer_padron_ruc",
    "lookup_ruc",
]
