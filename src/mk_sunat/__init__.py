"""Python library for SUNAT, Peru's tax authority."""

from mk_sunat.config import SunatConfig
from mk_sunat.errors import (
    AuthFailed,
    InvalidKey,
    InvalidRuc,
    NotFound,
    ProviderUnavailable,
    QuotaExhausted,
    SourceChanged,
    SunatError,
)
from mk_sunat.fetch import fetch_document
from mk_sunat.types import DocFile, DocKey, Fetched, FileKind

__version__ = "0.1.0"

__all__ = [
    "AuthFailed",
    "DocFile",
    "DocKey",
    "Fetched",
    "FileKind",
    "InvalidKey",
    "InvalidRuc",
    "NotFound",
    "ProviderUnavailable",
    "QuotaExhausted",
    "SourceChanged",
    "SunatConfig",
    "SunatError",
    "__version__",
    "fetch_document",
]
