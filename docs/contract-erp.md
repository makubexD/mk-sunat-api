# Contract: what `mk-invoice-erp` needs from `mk-sunat-api`

Sent by the `mk-invoice-erp` coordinator, 2026-11-30. This repo owns its code and its plans; this file is the public
surface the ERP codes against. Change it only by agreement: propose an edit here, and the coordinator updates the ERP
side (roadmap phase E2 `erp-sunat-port`, and E3 `erp-catalog` for the RUC lookup).

Background: `docs/plan-sunat.md` (decisions and measurements). ERP roadmap: `docs/plan-erp.md` in the bot repo, row
S1 ("downloads by key, SIRE registers, RUC and anexo lookup, exchange rate").

## 1. Shape

- A Python library, import name `mk_sunat`, Python `>=3.12`, async, built on `httpx` and `pydantic` v2 (the bot
  already depends on both). No HTTP service of its own: the ERP runs on one small box, and a second deploy for one
  user is not worth it.
- No global state, no reading of files or environment variables, no network at import. The caller passes a
  `SunatConfig` with every setting and secret value, and may pass its own `httpx.AsyncClient`. A `client` the caller
  passes must have no default headers or cookies that hold credentials.
- For the RUC lookup, the ERP downloads the padrón zips, stores the rows and refreshes them; the library reads only
  the open file it is given, and keeps nothing.
- Never logs or puts in an exception message a secret, a token, a clave SOL or a file's contents. Logs through the
  standard `logging` module under the `mk_sunat` logger.
- The ERP pins a released version (semver tag). Breaking changes bump the major version and are announced in this
  file's changelog (§7) first.
- Tests and fixtures use synthetic data only: placeholder RUCs `2000000000N`, "Ejemplo" names and streets.

## 2. Types

All `pydantic` models are frozen. Amounts are `Decimal`, dates `datetime.date`, times timezone-aware.

| Type | Fields |
| --- | --- |
| `DocKey` | `ruc_emisor` (11 digits), `tipo` (`"01"` factura, `"03"` boleta, `"07"` nota de crédito, `"08"` nota de débito, `"09"` guía remitente), `serie` (4 characters, upper-cased), `numero` (int ≥ 1), `modo` (`"recibido"` or `"emitido"`) |
| `FileKind` | enum `pdf`, `xml`, `cdr` |
| `DocFile` | `kind`, `filename`, `content` (bytes), `sha256` |
| `Fetched` | `key`, `files` (one per kind asked), `provider` (`"perunio"` or `"sol"`), `fetched_at`, `credits_left` (int or None, Perunio only) |
| `Establishment` | `codigo` (`str` or None: the 4-digit anexo code when given; `"0000"` is the domicilio fiscal), `tipo` (`str` or None: as SUNAT names it), `direccion`, `ubigeo` (6 digits or None). The anexo file has only the RUC, ubigeo and address, so from the padrón `codigo` and `tipo` are None. No entry can be identified as `"0000"`, and it isn't known whether the file repeats the domicilio fiscal. A caller that needs the 4-digit anexo code gets it from somewhere else |
| `Taxpayer` | `ruc`, `razon_social`, `estado` (e.g. `ACTIVO`), `condicion` (e.g. `HABIDO`), `direccion_fiscal`, `establishments` (the RUC's anexo rows; empty when it has none), `source` (`"padron"`), `fetched_at` (the `descargado_at` of the data, not the time of the lookup, so its age shows). `direccion_fiscal` is composed from the RUC file's address columns, without district names or ubigeo; it is `""` for a taxpayer with no address there (most rows have no ubigeo or street) |
| `Contribuyente` | in this order: `ruc`, `razon_social`, `estado`, `condicion`, `ubigeo`, `tipo_via`, `nombre_via`, `codigo_zona`, `tipo_zona`, `numero`, `interior`, `lote`, `departamento`, `manzana`, `kilometro`. A frozen dataclass; every field is `str`, and an empty value is `""` |
| `LocalAnexo` | in this order: `ruc`, `ubigeo`, `tipo_via`, `nombre_via`, `codigo_zona`, `tipo_zona`, `numero`, `kilometro`, `interior`, `lote`, `departamento`, `manzana`. A frozen dataclass; every field is `str`, and an empty value is `""` |
| `PadronMatch` | `contribuyente` (`Contribuyente`), `locales` (`tuple[LocalAnexo, ...]`), `descargado_at` (`datetime`, timezone-aware). A frozen dataclass |
| `ExchangeRate` | `date` (the date asked), `published_for` (the date the rate belongs to; earlier when the asked date has none), `compra`, `venta`, `source` |
| `RegisterEntry` | in this order: `ruc_emisor`, `tipo`, `serie`, `numero`, `numero_final`, `modo` (`"recibido"` in purchases, `"emitido"` in sales), `fecha_emision`, `moneda`, `base`, `igv`, `total`, `tipo_doc_contraparte`, `ruc_contraparte`, `razon_social_contraparte`. Apart from `modo`, the date and the amounts, each is `str`: the register's text, stripped and not validated, with `""` for none. So a row may not make a `DocKey` (types such as `12`, `14` or `50`, ranges, suppliers without a RUC). `numero` and `numero_final` keep leading zeros; `numero_final` ends a range. `ruc_emisor` in purchases is the supplier's document, which may not be a RUC. `tipo_doc_contraparte` is SUNAT's identity document code (such as `6` RUC, `1` DNI) and `ruc_contraparte` is that document's number, whatever its type. `base`, `igv` and `total` are in the currency of the taxpayer's books (soles for almost all), even when `moneda` is `USD`; `base` and `igv` cover taxed operations only (not exempt, export, ISC outside the base or IVAP), so `total` can be larger than their sum. The exchange rate is not returned |

## 3. Functions

```python
async def fetch_document(
    cfg: SunatConfig, key: DocKey, kinds: frozenset[FileKind] = frozenset({FileKind.pdf}),
    *, client: httpx.AsyncClient | None = None,
) -> Fetched

async def lookup_ruc(cfg: SunatConfig, ruc: str, *, source: PadronSource) -> Taxpayer

def leer_padron_ruc(archivo: IO[bytes]) -> Iterator[Contribuyente]
def leer_padron_anexo(archivo: IO[bytes]) -> Iterator[LocalAnexo]

async def exchange_rate(cfg: SunatConfig, day: date, *, client=None) -> ExchangeRate

async def list_register(cfg: SunatConfig, register: Literal["compras", "ventas"], period: str, *, client=None)
    -> list[RegisterEntry]          # period "YYYYMM", through SIRE
```

Behavior the ERP relies on:

- `fetch_document` tries the providers in `cfg.providers` order (default `("perunio", "sol")`). The SOL route is used
  only when `cfg.sol_enabled` is true (off by default, secondary query-only SOL user). The Drive cache is the ERP's,
  checked before calling this. A provider that answers "not found" ends the search (the document does not exist);
  one that is unavailable passes to the next.
- `fetch_document` downloads one file per kind, one after another, in the order `pdf`, `xml`, `cdr`. The first
  failure ends the call. `cfg.timeout_seconds` covers the whole call, all files together.
- On Perunio, tipo `"09"` raises `NotDownloadable`, an `InvalidKey`: it doesn't serve guías.
- A cancelled call raises `CancelledError`. Its files are on the `CancelledError` caught inside the task, or from the
  task's first `await`, `result()` or `exception()`. An outer `asyncio.timeout` or `wait_for` raises `TimeoutError`
  with them on its `__cause__`. Rely on `cfg.timeout_seconds`, not on an outer timeout.
- `lookup_ruc` validates the RUC check digit before calling the source. The library makes no network call for it.
  `PadronSource` is a protocol the ERP implements over its own database:
  `async def buscar(ruc: str) -> PadronMatch | None`. A `PadronMatch` holds `contribuyente` (the taxpayer's
  `Contribuyente` row), `locales` (its `LocalAnexo` rows) and `descargado_at` (timezone-aware: when those files were
  downloaded). `descargado_at` is the older of the two download dates of the data being served, also when the RUC has
  no anexo rows, since that absence comes from the anexo file too. `cfg.timeout_seconds` covers the call to the
  source.
- `leer_padron_ruc` and `leer_padron_anexo` yield `Contribuyente` and `LocalAnexo` rows from a zip the caller has
  opened in binary mode. They block, so run them off the event loop. A damaged download may fail only after the last
  row: **commit the new rows only when the iterator ends without an error**, and keep the old ones otherwise. Rows
  whose RUC isn't 11 digits are skipped (10 on 2026-12-01 across both files); more than 100 of them in one file
  raise `SourceChanged`.
- `exchange_rate` returns SUNAT's published rate (the one used for tax purposes). For a day with no publication
  (weekend, holiday) it returns the latest earlier one and says so in `published_for`.
- `list_register` lists only; it never returns files (SIRE cannot). None of what this file says about it was tried
  against SUNAT.
- `list_register` reads SUNAT's proposal (propuesta) for the period, not the register as filed. It returns every row,
  or fails: never a partial register. SUNAT's "no documents" answer, or a file with no rows, gives `[]`.
- `list_register` is SUNAT's official API, so neither `sol_enabled` nor `providers` affects it.
- SUNAT builds the register export in the background, which can take minutes. `cfg.timeout_seconds` covers the whole
  `list_register` call; a slow export raises `ProviderUnavailable`, and a retry asks for a new export. The ERP runs it
  as a job, with its own `SunatConfig` and a longer timeout (such as 120 s).
- Every async call has a total timeout from `cfg.timeout_seconds` (default 20).

## 4. Errors

One base class `SunatError`. The ERP maps each subclass to a reply or a retry; anything else is a bug. Every error
has two fields:

- `may_have_billed` (bool): the provider may have charged for the request that failed.
- `paid_files` (tuple of `DocFile`): the files already downloaded, and charged, earlier in the same call. It may
  include the file of the request that failed, when it was read in full and the failure came while the response
  closed.

| Error | Meaning | ERP reaction |
| --- | --- | --- |
| `InvalidKey` / `InvalidRuc` | Bad input. Caught before any network call, except that `InvalidKey` is also raised after a request, when Perunio answers 400 `SOLICITUD_INVALIDA`. `lookup_ruc` raises `InvalidRuc` before calling the source | Ask the person to correct it |
| `NotDownloadable` (an `InvalidKey`) | The key may be right, but the file can't be downloaded: Perunio answers 400 `NO_DESCARGABLE`, or the tipo is `"09"` (no request is made) | Don't ask the person to correct it; say the file can't be downloaded. Check for it before `InvalidKey` |
| `NotFound` | The source says the document or RUC does not exist; for `lookup_ruc`, the source returns None | Tell the person, no retry |
| `ProviderUnavailable` | Every enabled provider failed or timed out, or `lookup_ruc`'s source is too slow, or SIRE could not answer or finish the export in time; `retry_after` seconds or None | Retry as a job only when `may_have_billed` is False. When it is True (any 5xx, a timeout after connecting, an unusable file), don't retry automatically, or the same download may be paid twice |
| `QuotaExhausted` | Perunio has no credits and no other provider is enabled | Tell the admin |
| `AuthFailed` | A credential was rejected (Perunio key, SOL user). Also a missing or malformed API key (no request is made), SOL two-factor login, and any 403 other than an exhausted quota. For `list_register`, also a missing or malformed credential (no request is made) or one SUNAT refuses | Tell the admin, stop retrying |
| `SourceChanged` | Any answer that is neither the file asked for nor a known error, from Perunio too, not only a moved SOL endpoint. Also a padrón file that doesn't match the measured layout or the size limits, from the two readers; and a SIRE answer, file or row that isn't the expected layout | Tell the admin, stop retrying |

Outside `SunatError`: `DocKey` raises pydantic's `ValidationError` for a wrong Python type or `modo`;
`fetch_document` raises `ValueError` for empty or unknown `kinds`, or `providers` without `"perunio"`; `lookup_ruc`
raises `ValueError` for a match with another RUC or a naive `descargado_at`, and other errors of its source pass
through. `list_register` raises `ValueError` for another `register` or a `period` that isn't `YYYYMM`; SIRE calls are
free, so its errors always have `may_have_billed` False.

Any exception that ends `fetch_document` after downloading started, `CancelledError` included, keeps its type and has
`paid_files` (empty when nothing was downloaded). For one that isn't a `SunatError`, read it with
`getattr(error, "paid_files", ())`; it has no `may_have_billed`, so assume the pending request was charged.

## 5. Config

`SunatConfig` (frozen): `providers`, `sol_enabled` (default False), `perunio_api_key`, `sol_ruc`, `sol_user`,
`sol_password`, `sire_client_id`, `sire_client_secret` (all `SecretStr` or None), `timeout_seconds`. `list_register`
needs the two `sire_` values with `sol_ruc`, `sol_user` and `sol_password`. The ERP builds it from its secret store; this library
never reads one.

## 6. What the ERP builds on its side (for reference, not this repo's work)

- A `SunatPort` protocol in the bot mirroring §3, an adapter over `mk_sunat`, and a fake for its tests. E3's RUC
  lookup codes against the fake until E2 lands.
- The Drive cache and storing files, the "Buscar en SUNAT" entry in capture, the jobs that retry
  `ProviderUnavailable`, and admin notices.
- The bot's existing `sunat/` (validity check through SUNAT's official API) stays in the bot until a later plan
  decides whether it moves here.

## 7. Open items and changelog

Open, to settle before E2 starts:

1. **Closed.** Distribution: the ERP installs a pinned git tag, so this repo needs a remote. Decided 2026-12-01: a
   public GitHub repo.
2. **Closed.** The RUC and anexo source: SUNAT's padrón reducido, without a SOL login. Decided 2026-12-01.
   Perunio's API has no taxpayer lookup. `establishments` comes from the anexo file.

   The facts, measured on 2026-12-01: SUNAT publishes two zips under
   `https://www.sunat.gob.pe/descargaPRR/`, both modified that day (how often they change wasn't measured).
   `padron_reducido_ruc.zip` is 396 MB zipped, 1.6 GB unzipped, 18.6 million rows.
   `padron_reducido_local_anexo.zip` is 14 MB zipped, 51 MB unzipped, 782 thousand rows.
3. Registering a new anexo is a later addition (rare; see the ERP platform plan, catalog notes).

Changelog:

- 2026-11-30: first version (fetch by key, RUC and anexo lookup, exchange rate, registers).
- `v0.1.0` (2026-12-01): fetch only, through Perunio. `lookup_ruc` (with `Taxpayer` and `Establishment`),
  `exchange_rate`, `list_register` (with their types) and the SOL provider are not in it. `lookup_ruc` waits because
  Perunio has no taxpayer lookup, the library can't download the 396 MB padrón per lookup, and it keeps no files. A
  later phase decides who downloads and indexes it. Adds `may_have_billed` and `paid_files` (§4) and the
  `fetch_document` details in §3.
- `v0.1.0`: `may_have_billed` is True for any 5xx.
- `v0.2.0` (2026-12-01): `lookup_ruc` from the padrón reducido, with `source: PadronSource` in place of `client`, and
  `PadronMatch`, `leer_padron_ruc`, `leer_padron_anexo`, `Contribuyente`, `LocalAnexo`, `Taxpayer` and
  `Establishment` (`codigo` and `tipo` may be None). New `NotDownloadable`, a subclass of `InvalidKey`, for
  `NO_DESCARGABLE` and for guías. The former §8 items 1 to 13, accepted on 2026-12-01, are now in §1 to §4.
  `exchange_rate`, `list_register` and the SOL provider are still not in it.
- `v0.2.1`: any exception that ends `fetch_document` after downloading started carries `paid_files`, cancellation
  included (§3, §4). Accepted on 2026-12-07.
- `v0.3.0` (2026-12-08): `list_register`, through SUNAT's SIRE API, not tried against SUNAT. `RegisterEntry` replaces
  the 2026-11-30 shape: plain `ruc_emisor`, `tipo`, `serie`, `numero`, `numero_final` and `modo` instead of `key`, so
  every row is returned, and a new `tipo_doc_contraparte`. New config fields `sire_client_id` and
  `sire_client_secret`. The former §8 items 1 to 8, accepted on 2026-12-08, are now in §2 to §5. `exchange_rate` and
  the SOL provider are still not in it.

## 8. Proposed changes (not agreed yet)

Proposed after the review of `list_register` (2026-12-08). The code in `v0.3.0` already behaves this way.

1. **Size limits (§4):** a register download over 10 MiB zipped, 50 MB unzipped, 500,000 lines or 10,000 characters in
   a line raises `SourceChanged`. A very large month could reach them.
2. **Untrusted text (§2):** the text fields of `RegisterEntry` come from outside and are not filtered, control
   characters included. The ERP escapes them for HTML, CSV (a name may start with `=`) and logs, and checks a document
   number before treating it as a RUC.
3. **`exchange_rate` (§3):** it reads SUNAT's public file, which holds one date. It returns a rate only when that date
   is the day asked for, so `published_for` equals `date`; any other day, past or future, raises `NotFound`. It does
   not return the latest earlier rate. `source` is the file's URL.

Item 3 was proposed on 2026-12-14 with the code for 0.4.0. So was this:

4. **`exchange_rate` errors (§4):** `NotFound` when the file lists another date. `ProviderUnavailable`
   (`may_have_billed` False, `retry_after` if given) when SUNAT can't be reached, is too slow, or answers 429 or 5xx.
   `SourceChanged` for any other status, a compressed or oversized body, or a line that isn't one plausible rate.
