# mk-sunat-api

A Python library for SUNAT, Peru's tax authority. Import name: `mk_sunat`. It needs Python 3.12 or later and is
async, built on `httpx` and `pydantic`.

## What it does today

- It downloads the files of one invoice-type document (`pdf`, `xml`, `cdr`) through Perunio, a paid provider.
  Document types: `01`, `03`, `07` and `08`. Perunio doesn't serve guías (`09`).
- It looks up a RUC and its anexos in SUNAT's public padrón reducido, over rows that you download and store.
- It lists a month of the SIRE purchase or sales register through SUNAT's official API. **Not yet tried against
  SUNAT** (see below).
- It reads today's USD exchange rate from SUNAT's public file.
- It checks whether SUNAT has a document, through apiperu (see below).

Not in this version: past exchange rates, issuing documents, and the SOL portal route. `SunatConfig` accepts
`"sol"`, but nothing uses that route yet.

## Install

From a release tag. The package is not on PyPI.

```bash
uv add "mk-sunat-api @ git+https://github.com/makubexD/mk-sunat-api.git@v0.3.0"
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
- **`error.paid_files`:** the files this call had already downloaded, and been charged for, when it failed. Save
  them, and ask only for the missing kinds.
- **`error.may_have_billed`:** whether the request that failed may have been charged too. It is `False` when the
  request never left (a connection that failed or timed out) or Perunio answered with an error status below 500. It
  is `True` for any 5xx, since a server or gateway error can come after the charge. It is also `True` when the
  request may have reached Perunio and no complete, usable answer was read: a later timeout, a dropped connection, or
  a file that is compressed, too large or not the kind asked for. When the whole call exceeds `timeout_seconds`, it is
  always `True`. It says nothing about the
  earlier files in `paid_files`. If the failure came while the response of a fully read file was closing, that file is
  in `paid_files` even though the flag refers to its request: you have it, so don't ask for it again.
- **Before you retry:** when it is `True`, don't retry automatically, or you may pay for the same file twice. Check
  your Perunio account first.
- **Other exceptions and cancellation:** an exception that isn't a `SunatError`, `CancelledError` included, keeps its
  type and also gets `paid_files` when it ends a call that had started downloading. Read it with
  `getattr(error, "paid_files", ())`, since errors raised before that don't have it. It has no `may_have_billed`, so
  assume the pending request may have been charged. Copy the files out and drop the exception: its traceback still
  references the request.
- **Where a cancelled call's files are:** on the `CancelledError` you catch inside the task, or from the first
  `await`, `result()` or `exception()` of the task; later reads get a new one without them. Under your own `asyncio.timeout` or
  `wait_for` you get a `TimeoutError`, and the files are on its `__cause__`.
- **`fetched.credits_left`:** the downloads left, from Perunio's `X-Perunio-Descargas-Restantes` header on the last
  download. It is `None` when the header is missing or unreadable.

## Checking a document

`validate_document` asks [apiperu](https://apiperu.dev), a third party with a monthly quota, whether SUNAT has a
document with this issuer, type, series, number, date and total. It only answers: it returns no PDF or XML, never
retries and keeps no count of the quota. All values below are placeholders.

```python
import datetime
from decimal import Decimal

from pydantic import SecretStr

from mk_sunat import DocKey, SunatConfig, validate_document


async def check(token: str) -> None:
    config = SunatConfig(apiperu_token=SecretStr(token))
    key = DocKey(
        ruc_emisor="20000000001", tipo="01", serie="F001", numero=1, modo="recibido"
    )
    result = await validate_document(
        config, key, issue_date=datetime.date(2026, 1, 15), total=Decimal("118.00")
    )
    ...  # result.estado is "accepted", "not_found" or "unknown"; result.codigo is SUNAT's code
```

`not_found` doesn't prove the document is false: SUNAT may not have it yet. It raises `AuthFailed` (a missing,
malformed or refused token), `InvalidKey` (fields apiperu refused, or a total that is negative, too large, not a
number or has more than two decimals), `QuotaExhausted`, `ProviderUnavailable` or `SourceChanged`.

## RUC lookup

The lookup reads SUNAT's two public files, under `https://www.sunat.gob.pe/descargaPRR/`. The library downloads
nothing and stores nothing:

| File | Reader | Rows | Size on 2026-12-01 |
| --- | --- | --- | --- |
| `padron_reducido_ruc.zip` | `leer_padron_ruc` | `Contribuyente`, one per RUC | 396 MB, 1.6 GB unzipped |
| `padron_reducido_local_anexo.zip` | `leer_padron_anexo` | `LocalAnexo`, several per RUC | 14 MB, 51 MB unzipped |

1. **Download** each zip to disk. Treat it as untrusted input, and cap the size of what you download. Note the time,
   with its timezone: it is the data's `descargado_at`.
2. **Read** it from a file you open in binary mode. The readers block (the RUC file took about four minutes in one
   measured run, without storing the rows), so run the whole load off the event loop, for example with
   `asyncio.to_thread`. They yield one row at a time.
3. **Replace your rows only after a clean end.** A damaged download may fail only after the last row. Load into a
   staging table, say, and swap it in only when the iterator ends without an error. On an error, keep the old rows.
4. **Look up** through a `PadronSource`: your class with `async def buscar(ruc)`, which returns a `PadronMatch`, or
   `None` when you store no row for the RUC. A `PadronMatch` holds `contribuyente` (the `Contribuyente` row),
   `locales` (a tuple of its `LocalAnexo` rows) and `descargado_at` (with a timezone). `buscar` must not block the
   event loop and must let cancellation through, or the timeout can't end it.

```python
from collections.abc import Callable, Iterable
from pathlib import Path

from mk_sunat import (
    Contribuyente,
    PadronSource,
    SunatConfig,
    Taxpayer,
    leer_padron_ruc,
    lookup_ruc,
)


def load(path: Path, replace_rows: Callable[[Iterable[Contribuyente]], None]) -> None:
    # replace_rows is yours: it must keep the old rows if the iterator raises.
    with path.open("rb") as archivo:
        replace_rows(leer_padron_ruc(archivo))


async def look_up(ruc: str, source: PadronSource) -> Taxpayer:
    return await lookup_ruc(SunatConfig(), ruc, source=source)
```

Run `load` with `await asyncio.to_thread(load, path, replace_rows)`. The anexo file loads the same way with
`leer_padron_anexo`.

About the result:

- `fetched_at` is the `descargado_at` of your data, not the time of the lookup, so its age shows.
- `direccion_fiscal` is joined from the address columns, without district names or ubigeo. It is `""` when the row
  has no address, which is true of most rows.
- `establishments` holds the RUC's anexo rows, and is empty when it has none. Their `codigo` and `tipo` are `None`:
  the padrón doesn't give them. A `ubigeo` that isn't 6 digits is `None`.
- `timeout_seconds` covers the call to your source.
- The files are read as cp1252. A very few of their lines are UTF-8, so the accented letters in those come out
  garbled.
- Text from the padrón is untrusted too, and may hold control characters: escape it when you log or show it.
- Readers skip rows whose RUC isn't 11 digits, and raise `SourceChanged` after more than 100 of them.

## SIRE registers

```python
from pydantic import SecretStr

from mk_sunat import RegisterEntry, SunatConfig, list_register


async def purchases(secrets: dict[str, str]) -> list[RegisterEntry]:
    config = SunatConfig(
        sol_ruc=SecretStr(secrets["sol_ruc"]),
        sol_user=SecretStr(secrets["sol_user"]),
        sol_password=SecretStr(secrets["sol_password"]),
        sire_client_id=SecretStr(secrets["sire_client_id"]),
        sire_client_secret=SecretStr(secrets["sire_client_secret"]),
        timeout_seconds=120,
    )
    return await list_register(config, "compras", "202607")
```

The client id and secret are generated in SOL for the SIRE. Use a secondary SOL user with only the permissions it
needs: SUNAT's SIRE API can also file a register, although this library only reads.

- **Not verified against SUNAT.** The requests and the file layout come from third-party copies and notes of SUNAT's
  manuals (`docs/plan-sunat-sire.md`). An answer or a file that differs raises `SourceChanged` rather than being
  guessed at.
- It reads SUNAT's **proposal** for the period, not the register as filed.
- Every row is returned, or the call fails: never a partial register. `ruc_emisor`, `tipo`, `serie`, `numero` and
  `numero_final` are the register's text, not validated, so a row may not make a `DocKey` (another type such as `12`
  or `14`, a range of boletas, a supplier without a RUC).
- `base`, `igv` and `total` are in the currency of the books (soles for almost all), even when `moneda` is `USD`.
  `base` and `igv` cover taxed operations only, so `total` can be larger than their sum.
- `ruc_contraparte` is the counterparty's document number and `tipo_doc_contraparte` its type (such as `6` RUC or `1`
  DNI). In sales it can be a DNI, or `""`.
- A period with no documents gives `[]`.
- The text fields are untrusted: escape them for HTML, CSV (a name may start with `=`) and logs, and check a
  document number before treating it as a RUC.
- A download over 10 MiB zipped, 50 MB unzipped, 500,000 lines or 10,000 characters in a line raises `SourceChanged`.
- SUNAT builds the export in the background. The default 20 s timeout may be too short.
- `httpx` logs each request URL at `INFO`, and SUNAT puts the client id (not the secret) in the token URL.

## Exchange rate

```python
rate = await exchange_rate(cfg, today_in_peru)
print(rate.compra, rate.venta)
```

It reads `https://www.sunat.gob.pe/a/txt/tipoCambio.txt`, the file SUNAT's home page shows. It needs no credential.
The file holds one date, today's: any other date raises `NotFound`, past ones included. The library stores and caches
nothing, and makes no retry. A client you pass must have no credential headers or cookies. When the file moves to the next day, and what it lists on holidays, has not been measured.

## Errors

All of these are subclasses of `SunatError`.

| Error | When |
| --- | --- |
| `InvalidKey` | A key field is wrong, or Perunio refuses the request as invalid |
| `NotDownloadable` | The type is a guía, or Perunio can't give this file. The key may be right. It is an `InvalidKey`, so catch it first |
| `InvalidRuc` | `lookup_ruc` got a RUC that isn't valid; your source isn't called |
| `NotFound` | Perunio doesn't find the document, or your source has no such RUC |
| `AuthFailed` | A credential is missing, malformed or refused (Perunio key, SOL user, SIRE client), or Perunio reports two-factor login |
| `QuotaExhausted` | No downloads left |
| `ProviderUnavailable` | Perunio or the SIRE is unreachable, too slow, rate limiting or failing (`retry_after` may give seconds), or your padrón source is too slow |
| `SourceChanged` | An answer from Perunio or the SIRE isn't what is expected, a padrón or SIRE file is damaged, over a size limit or not in the known layout |

`DocKey` raises pydantic's `ValidationError` for a wrong Python type or an unknown `modo`. `fetch_document` raises
`ValueError` for empty or unknown `kinds`, or when `providers` doesn't include `"perunio"`. `lookup_ruc` raises
`ValueError` when your source's match is for another RUC or its `descargado_at` has no timezone, and passes your
source's other errors through. `list_register` raises `ValueError` for another `register` or a `period` that isn't
`YYYYMM`.

## Development

```bash
uv run pytest -q --cov
uv run ruff check . && uv run ruff format --check .
uv run mypy src
uv build
```

Tests never call Perunio or SUNAT. No license file is included.
