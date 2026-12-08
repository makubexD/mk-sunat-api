# Plan: SIRE purchase and sales registers (phase 4, `v0.3.0`)

`list_register(cfg, register, period, *, client=None) -> list[RegisterEntry]`, as `docs/contract-erp.md` §3 names it,
through SUNAT's official SIRE API. Synthetic data only: **no call to SUNAT is made by this plan**. The live check is
an open item in the roadmap, not a step.

## Sources, and how much to trust them

SUNAT's site refused our automated fetches, so nothing here was read from it. **None of this was verified by us.**

- A [GitHub copy of the official manuals, v22](https://github.com/olanoit/ol_new_apps/tree/HEAD/docs/sire/oficial)
  (older than the current ones): the token request and the export, ticket and download services.
- A [third party's notes on manuals v28 and v29](https://github.com/contaperu/contaperu/blob/HEAD/contaperu/datos/sunat/sire_api.json):
  ticket states, the download's parameters, the "nothing to export" codes, the column order of the two files and the
  currency of the amounts. Some of it they measured.

We copy no code and no data from either. Paged JSON listing routes seen in other projects are not in the manuals, so
they are not used.

## Decisions

- The export of SUNAT's **proposal** (propuesta) is read, not the register as filed.
- One call: token, ask for the export, poll its ticket, download the zip, parse the TXT. No retry, nothing stored.
- `cfg.timeout_seconds` covers all of it.
- `RegisterEntry` is exactly the one in contract §2. A row that can't be one (another tipo, a range, a supplier
  without a RUC) fails the whole call with `SourceChanged`: never a partial register. Widening it is proposed in §8.
- No new dependency.

## Step 1: Share the HTTP helpers `[worker:low]`

Files: new `src/mk_sunat/_http.py`, `src/mk_sunat/perunio.py`.

Move, unchanged in behaviour, from `perunio.py` into `_http.py`, dropping the leading underscore: `_BearerAuth`
(`BearerAuth`), `_is_compressed` (`is_compressed`), `_header_count` (`header_count`, with its `_HEADER_COUNT`
pattern), `_read_capped` (`read_capped`) and `_NEVER_SENT` is **not** moved. `BearerAuth` takes a `SecretStr`; rename
its parameter to `token`. `perunio.py` imports them. Change no test.

Test: `uv run pytest -q tests/test_perunio.py tests/test_fetch.py && uv run mypy src && uv run ruff check src`

## Step 2: `RegisterEntry` and the SIRE credentials `[worker:low]`

Files: `src/mk_sunat/types.py`, `src/mk_sunat/config.py`, `tests/test_types.py`, `tests/test_config.py`.

- `types.py`: frozen model `RegisterEntry` with, in this order, `key: DocKey`, `fecha_emision: date`, `moneda: str`,
  `base: Decimal`, `igv: Decimal`, `total: Decimal`, `ruc_contraparte: str`, `razon_social_contraparte: str`.
  Docstring: amounts are in the currency the taxpayer keeps its books in (soles for almost all), even when `moneda`
  is another; `ruc_contraparte` is the counterparty's document number as the register gives it, which in sales may be
  a DNI or another document, and `""` when there is none.
- `config.py`: `sire_client_id: SecretStr | None = None` and `sire_client_secret: SecretStr | None = None`, after
  `sol_password`, with a comment: the API credentials generated in SOL for the SIRE.

Cases (each docstring starts with "Plan sire step 2"):

| Case | Expected |
| --- | --- |
| `RegisterEntry` built with valid values | fields read back; assigning `total` raises `ValidationError` |
| `SunatConfig()` | both new fields are None |
| `SunatConfig(sire_client_secret="synthetic-secret")` | `repr(cfg)` doesn't contain `synthetic-secret` |

Test: `uv run pytest -q tests/test_types.py tests/test_config.py && uv run mypy src`

## Step 3: Read the exported file `[worker]`

Files: new `src/mk_sunat/sire_txt.py`, new `tests/test_sire_txt.py`.

```python
Register = Literal["compras", "ventas"]
def leer_propuesta(contenido: bytes, register: Register, ruc: str, period: str) -> list[RegisterEntry]
```

`contenido` is the downloaded zip. Everything in it is untrusted. Every failure raises `SourceChanged` with a message
starting `sire: ` that holds no value from the file (the one exception is the list of tipos below). Don't chain the
original exception (`from None`).

**Zip.** Exactly one member, name ending `.txt` (any case), compression stored or deflated, not encrypted
(`flag_bits & 1`), declared `file_size` at most `_MAX_TXT_BYTES = 50_000_000`. Read at most that many bytes plus one,
and refuse more. A damaged zip (`zipfile.BadZipFile`, `zlib.error`, `EOFError`, `OSError`, `NotImplementedError`) is
refused too.

**Text.** Strict UTF-8; strip every leading `﻿` (SUNAT can send two). Split on `\n`, drop a trailing `\r`, skip
blank lines. No line at all is refused. Split fields on `|`.

**Header.** The first line. For each column the reader uses, the stripped, case-folded header label at that 0-based
index must equal the label below; otherwise refuse.

| Index in `ventas` | Index in `compras` | Value | Label in `ventas` / `compras` |
| --- | --- | --- | --- |
| 0 | 0 | own RUC | `Ruc` |
| 2 | 2 | period | `Periodo` |
| 4 | 4 | issue date | `Fecha de emisión` |
| 6 | 6 | tipo | `Tipo CP/Doc.` |
| 7 | 7 | serie | `Serie del CDP` |
| 8 | 9 | numero | `Nro CP o Doc. Nro Inicial (Rango)` |
| 9 | 10 | last numero of a range | `Nro Final (Rango)` |
| 11 | 12 | counterparty document | `Nro Doc Identidad` |
| 12 | 13 | counterparty name | `Apellidos Nombres/ Razón Social` |
| 14, 15 | 14, 16, 18 | base (sum) | `BI Gravada`, `Dscto BI` / `BI Gravado DG`, `BI Gravado DGNG`, `BI Gravado DNG` |
| 16, 17 | 15, 17, 19 | IGV (sum) | `IGV / IPM`, `Dscto IGV / IPM` / `IGV / IPM DG`, `IGV / IPM DGNG`, `IGV / IPM DNG` |
| 25 | 24 | total | `Total CP` |
| 26 | 25 | currency | `Moneda` |

Keep these indexes in one frozen dataclass per register.

**Rows.** A header with no rows returns `[]`. For each row:

- fewer fields than the currency index plus one: refuse;
- the own RUC must equal `ruc` and the period must equal `period`, else refuse;
- date `dd/mm/yyyy`;
- an amount is `-?[0-9]{1,15}(\.[0-9]{1,10})?` as a `Decimal`, or empty meaning 0; anything else is refused. The
  discount columns of `ventas` come negative, so base and IGV are plain sums;
- currency `[A-Z]{3}`, else refuse (this also catches a `|` inside a name, which shifts the columns);
- counterparty document and name are stripped; a value of `-` becomes `""`;
- key: `DocKey(ruc_emisor=..., tipo=..., serie=..., numero=int(...), modo=...)`; in `ventas` the issuer is `ruc` and
  `modo` is `"emitido"`, in `compras` the issuer is the counterparty document and `modo` is `"recibido"`. `numero`
  must be `[0-9]{1,12}`.

A row **doesn't fit** when `DocKey` raises `InvalidKey`, `numero` isn't digits, or the range's last number is
non-empty and differs from `numero`. Don't stop at the first one: after reading every row, if any didn't fit, raise
`SourceChanged("sire: N of M rows don't fit RegisterEntry (tipos: 12, 14)")`, listing the sorted distinct tipos of
those rows that match `[0-9]{2}`. Wrong amounts, dates or layout refuse at once.

Tests build the zip in memory from the header and rows written in the test. Own RUC `20000000001`, counterparty
`20000000028`, names "Proveedor Ejemplo" / "Cliente Ejemplo". Use the full headers: 40 labels for `ventas`, 41 for
`compras` (any text in the unused ones). Each docstring starts with "Plan sire step 3".

| Case | Expected |
| --- | --- |
| a factura in `ventas`, base 100, IGV 18, total 118 | one entry, issuer `20000000001`, `emitido`, those `Decimal`s |
| a `07` credit note in `ventas`: base 0, discount -100, IGV 0, discount -18, total -118 | base -100, IGV -18, total -118 |
| a purchase with bases 100, 50, 10 and IGV 18, 9, 1.8 | base 160, IGV 28.8, issuer `20000000028`, `recibido` |
| a USD row | `moneda` `"USD"`, amounts as in the file |
| two BOMs and CRLF line ends | read normally |
| header only | `[]` |
| sales boleta `03` with an 8-digit DNI | `ruc_contraparte` is the DNI |
| sales boleta with `-` as document and name | both `""` |
| range last number equal to `numero` | one entry |
| rows of tipo `14` serie `S001`... and `12` serie `001`, plus a good one | `SourceChanged`, message has `2 of 3` and `12, 14` |
| a range 1 to 5 | `SourceChanged` |
| purchase whose supplier document is a DNI | `SourceChanged` |
| a row of another RUC; a row of another period | `SourceChanged` |
| a header with two used columns swapped | `SourceChanged` |
| amounts `NaN`, `1e5`, `abc` | `SourceChanged` each |
| a name holding a `\|` | `SourceChanged` |
| a short row; bad date `2026-07-01` | `SourceChanged` |
| not a zip; two members; member `a.csv`; `_MAX_TXT_BYTES` patched small; invalid UTF-8; empty file | `SourceChanged` each |
| a refused row holding "Cliente Ejemplo" | the message doesn't contain it, and `__cause__` is None |

The tipo `14` row has numero `7`; `14` and `12` are not tipos `DocKey` accepts.

Test: `uv run pytest -q tests/test_sire_txt.py && uv run mypy src && uv run ruff check . && uv run ruff format --check .`

## Step 4: The SIRE client and `list_register` `[worker]`

Files: new `src/mk_sunat/sire.py`, new `tests/test_sire.py`. Follow the safety pattern of `perunio.py` and
`fetch.py`: read them first. Use `_http.py` (`BearerAuth`, `read_capped`, `is_compressed`, `header_count`) and
`sire_txt.leer_propuesta` and `sire_txt.Register`.

```python
async def list_register(cfg, register: Register, period: str, *, client: httpx.AsyncClient | None = None) -> list[RegisterEntry]
```

**Before any request:** `register` not `compras`/`ventas`, or `period` not `20[0-9]{2}(0[1-9]|1[0-2])`, raises
`ValueError`. `sol_ruc`, `sol_user`, `sol_password`, `sire_client_id` and `sire_client_secret` must all be present
and non-empty, `sol_ruc` must pass `is_valid_ruc`, and the client id must match `[A-Za-z0-9-]{1,100}`; otherwise
`AuthFailed`. `sol_enabled` and `providers` are ignored. Without a `client`, create one and close it.

**Requests.** All with `follow_redirects=False`, `Accept-Encoding: identity`, streamed and capped.

1. `POST https://api-seguridad.sunat.gob.pe/v1/clientessol/{client_id}/oauth2/token/`, form fields
   `grant_type=password`, `scope=https://api-sire.sunat.gob.pe`, `client_id`, `client_secret`,
   `username` (RUC followed by the SOL user, no separator; one function builds it) and `password`. Pass
   `auth=httpx.Auth()` so the client's own auth isn't sent. Answer: `access_token` (non-empty, kept as `SecretStr`).
2. Base `https://api-sire.sunat.gob.pe/v1/contribuyente/migeigv/libros`, header from `BearerAuth(token)`. GET
   `compras`: `/rce/propuesta/web/propuesta/{period}/exportacioncomprobantepropuesta` with `codTipoArchivo=0`,
   `codOrigenEnvio=2`. `ventas`: `/rvie/propuesta/web/propuesta/{period}/exportapropuesta` with `codTipoArchivo=0`.
   Answer: `numTicket` matching `[0-9A-Za-z-]{1,40}`. A 422 whose `errors[].cod` are all among `1070`, `1518` and `1124`
   returns `[]`.
3. GET `/rvierce/gestionprocesosmasivos/web/masivo/consultaestadotickets` with `perIni`, `perFin` (both `period`),
   `page=1`, `perPage=20`, `numTicket`, `codLibro` (`080000` compras, `140000` ventas), `codOrigenEnvio=2`. Answer:
   `registros[]` with `numTicket`, `codEstadoProceso`, `codProceso`, `archivoReporte[]` (may be null or missing);
   each file has `nomArchivoReporte` and `codTipoAchivoReporte` **or** `codTipoArchivoReporte` (may be null: send
   `""`). Take the record with our ticket. State `06` or `04`: it must have exactly one file, else `SourceChanged`.
   State `03`: `SourceChanged`. Any other state, or no record: `await asyncio.sleep(_POLL_SECONDS)` (2.0) and ask
   again.
4. GET `/rvierce/gestionprocesosmasivos/web/masivo/archivoreporte` with `nomArchivoReporte`,
   `codTipoArchivoReporte`, `perTributario`, `codProceso`, `numTicket`, `codLibro`. The body is the zip, at most
   `_MAX_ZIP_BYTES` (10 MiB). JSON answers are capped at 1 MiB.

Return `leer_propuesta(content, register, ruc, period)`, run with `asyncio.to_thread`.

Validate JSON with pydantic models (`hide_input_in_errors=True`); strings that go back to SUNAT have a
`max_length` of 200.

**Errors** (every one has `may_have_billed` False; messages start `SIRE ` and hold no response text beyond the HTTP
status and numeric error codes):

| Condition | Error |
| --- | --- |
| `httpx.HTTPError` | `ProviderUnavailable` |
| 429 or 5xx | `ProviderUnavailable`, `retry_after` from `Retry-After` |
| 401, 403; also 400 from the token request | `AuthFailed` |
| any other status, a compressed or oversize body, an answer that doesn't validate | `SourceChanged` |
| `cfg.timeout_seconds` passes | `ProviderUnavailable` |

No traceback may hold a credential or the token: as `perunio._exchange` does, the function that sends returns the
error instead of raising it, never chains the `httpx` or pydantic exception, and the timeout is raised outside the
`except`.

Tests use `httpx.MockTransport` with a handler that records requests, patch `_POLL_SECONDS` to 0, and build the zip in
the test (header-only, or one factura row; the own RUC is `20000000001`). Credentials are obviously synthetic
(`synthetic-secret`). Each docstring starts with "Plan sire step 4".

| Case | Expected |
| --- | --- |
| `ventas` happy path, ticket state `05` once then `06` | one entry; paths in order token, export, status, status, download; token form fields and `username` `20000000001EJEMPLO1`; API requests carry `Bearer <token>`, the token request has no `Authorization` |
| `compras` happy path (header-only file) | `[]`; the RCE export path, `codLibro` `080000`, the download's six parameters |
| file type key spelled `codTipoArchivoReporte`, and the other spelling | sent on the download |
| client with its own `auth` | not sent to the token request |
| `period` `202613`, `2026-07`, `""`; register `x` | `ValueError`, no request |
| each of the five credentials missing; bad RUC; client id `a/b` | `AuthFailed`, no request |
| token 400, token 401, API 403 | `AuthFailed` |
| export 422 with `1070` | `[]`, nothing after it |
| export 422 with `1007` | `SourceChanged`, message has `422` and `1007` |
| status 429 with `Retry-After: 30` | `ProviderUnavailable`, `retry_after` 30 |
| 500; `httpx.ConnectError` | `ProviderUnavailable` |
| 302; non-JSON 200; oversize JSON (patched cap); oversize zip (patched cap); `Content-Encoding: gzip` | `SourceChanged` |
| state `03`; state `06` with no file; with two files | `SourceChanged` |
| ticket never finishes, `timeout_seconds=0.05` | `ProviderUnavailable` |
| for a token 401, a connect error and the timeout | `str(error)`, `repr(error)` and the formatted traceback with `capture_locals=True` hold neither `synthetic-secret`, `synthetic-password` nor the token |

Test: `uv run pytest -q tests/test_sire.py && uv run mypy src && uv run ruff check . && uv run ruff format --check .`

## Step 5: Release surface and documents `[inline: public API and user-facing text]`

Files: `src/mk_sunat/__init__.py` (export `list_register`, `RegisterEntry`; `__version__ = "0.3.0"`),
`tests/test_package.py`, `uv.lock` if it records the version, `README.md` (a "SIRE registers" section: credentials,
what comes back, the limits above), `docs/contract-erp.md` (§8 only: config fields, rows that don't fit,
counterparty document, currency of the amounts, proposal and not filed register, timeout, empty period and
`ValueError`), `docs/plan-sunat.md` (SIRE facts, the live check as an open item, what the owner creates in SOL).

Test: `uv run pytest -q tests/test_package.py && uv run mypy src`
