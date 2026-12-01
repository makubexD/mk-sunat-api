# mk-sunat-api

A Python library for SUNAT, Peru's tax authority. Import name: `mk_sunat`. It needs Python 3.12 or later and is
async, built on `httpx` and `pydantic`.

## What it does today

It downloads the files of one invoice-type document (`pdf`, `xml`, `cdr`) through Perunio, a
paid provider. Document types: `01`, `03`, `07` and `08`. Perunio doesn't serve guías (`09`).

Not in this version: RUC and anexo lookup, the exchange rate, the SIRE registers, issuing documents, and the SOL
portal route. `SunatConfig` accepts `"sol"` and its credentials, but nothing uses them yet.

## Install

From a release tag. The package is not on PyPI.

```bash
uv add "mk-sunat-api @ git+https://github.com/makubexD/mk-sunat-api.git@v0.1.0"
```

## Example

The library reads no files or environment variables: you pass the key from your own secret store. All values below
are placeholders.

```python
from pydantic import SecretStr

from mk_sunat import DocKey, FileKind, SunatConfig, SunatError, fetch_document


async def download(api_key: str) -> None:
    config = SunatConfig(perunio_api_key=SecretStr(api_key))
    key = DocKey(
        ruc_emisor="20000000001", tipo="01", serie="F001", numero=1, modo="recibido"
    )
    try:
        fetched = await fetch_document(
            config, key, frozenset({FileKind.pdf, FileKind.xml})
        )
    except SunatError as error:
        for file in error.paid_files:
            ...  # keep it: it was already charged
        if error.may_have_billed:
            ...  # check your Perunio account before asking again
        raise
    for file in fetched.files:
        ...  # file.kind, file.filename, file.content, file.sha256
```

`modo` is `"recibido"` for a purchase and `"emitido"` for a sale. Pass `client=` to use your own
`httpx.AsyncClient`; the library leaves it open. Give it no default headers or cookies that hold credentials: `httpx`
would send them to Perunio. The library sets its own `Authorization` for each request.

Files come one at a time, in the order `pdf`, `xml`, `cdr`, and the first failure ends the call.
`timeout_seconds` (default 20) covers the whole call, all files together.

The files and names come from Perunio. The library checks their size (10 MiB at most), their first bytes and the
characters and extension of the name, but doesn't parse them. Treat them as untrusted input: parse XML with external
entities and DTDs off, and before opening a CDR zip limit its entry count and unpacked size and check entry paths.

## Billing

Perunio charges each successful download.

- **A repeat download is charged again.** The library keeps no files and has no cache, so store what you get. It
  never retries on its own.
- **`error.paid_files`:** the files this call had already downloaded, and been charged for, before it failed. Save
  them, and ask only for the missing kinds.
- **`error.may_have_billed`:** whether the request that failed may have been charged too. It is `False` when the
  request never left (a connection that failed or timed out) or Perunio answered with an error status below 500. It
  is `True` for any 5xx, since a server or gateway error can come after the charge. It is also `True` when the
  request may have reached Perunio and no complete, usable answer was read: a later timeout, a dropped connection, or
  a file that is compressed, too large or not the kind asked for. When the whole call exceeds `timeout_seconds`, it is
  always `True`. It doesn't cover `paid_files`.
- **Before you retry:** when it is `True`, don't retry automatically, or you may pay for the same file twice. Check
  your Perunio account first.
- **A call you cancel** raises `CancelledError`, with neither field: files already downloaded are lost, and may have
  been charged.
- **`fetched.credits_left`:** the downloads left, from Perunio's `X-Perunio-Descargas-Restantes` header on the last
  download. It is `None` when the header is missing or unreadable.

## Errors

All of these are subclasses of `SunatError`.

| Error | When |
| --- | --- |
| `InvalidKey` | A key field is wrong, the type is a guía, or Perunio refuses the request as invalid or not downloadable |
| `NotFound` | Perunio doesn't find the document |
| `AuthFailed` | The API key is missing or refused, or Perunio reports SOL credentials rejected or two-factor login |
| `QuotaExhausted` | No downloads left |
| `ProviderUnavailable` | Perunio is unreachable, too slow, rate limiting or failing; `retry_after` may give seconds |
| `SourceChanged` | The answer is neither the file asked for nor a known error |
| `InvalidRuc` | Not raised yet |

`DocKey` raises pydantic's `ValidationError` for a wrong Python type or an unknown `modo`. `fetch_document` raises
`ValueError` for empty or unknown `kinds`, or when `providers` doesn't include `"perunio"`.

## Development

```bash
uv run pytest -q --cov
uv run ruff check . && uv run ruff format --check .
uv run mypy src
uv build
```

Tests never call Perunio or SUNAT. No license file is included.
