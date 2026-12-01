"""Errors raised by mk_sunat."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mk_sunat.types import DocFile


class SunatError(Exception):
    """Base error. Its text is the message only, never the files it carries."""

    def __init__(
        self,
        message: str = "",
        *,
        may_have_billed: bool = False,
        paid_files: tuple[DocFile, ...] = (),
    ) -> None:
        super().__init__(message)
        #: True when the provider may have charged for the request that failed.
        self.may_have_billed = may_have_billed
        #: Files already downloaded, and charged, earlier in the same call.
        self.paid_files = paid_files


class InvalidKey(SunatError):
    """A document key has a wrong field."""


class NotDownloadable(InvalidKey):
    """The key may be right, but the provider can't give its file."""


class InvalidRuc(SunatError):
    """A RUC is not valid."""


class NotFound(SunatError):
    """The source has no such document or record."""


class ProviderUnavailable(SunatError):
    """The provider could not answer."""

    def __init__(
        self,
        message: str = "",
        *,
        may_have_billed: bool = False,
        paid_files: tuple[DocFile, ...] = (),
        retry_after: int | None = None,
    ) -> None:
        super().__init__(
            message, may_have_billed=may_have_billed, paid_files=paid_files
        )
        self.retry_after = retry_after


class QuotaExhausted(SunatError):
    """The provider's quota or credits ran out."""


class AuthFailed(SunatError):
    """The credentials were refused."""


class SourceChanged(SunatError):
    """A source answered in a shape the library does not know."""
