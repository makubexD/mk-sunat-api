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
  `SunatConfig` with every setting and secret value, and may pass its own `httpx.AsyncClient`.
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
| `Establishment` | `codigo` (anexo code, 4 digits; `"0000"` is the domicilio fiscal), `tipo` (as SUNAT names it), `direccion`, `ubigeo` (6 digits or None) |
| `Taxpayer` | `ruc`, `razon_social`, `estado` (e.g. `ACTIVO`), `condicion` (e.g. `HABIDO`), `direccion_fiscal`, `establishments` (list, may be empty when the source gives none), `source`, `fetched_at` |
| `ExchangeRate` | `date` (the date asked), `published_for` (the date the rate belongs to; earlier when the asked date has none), `compra`, `venta`, `source` |
| `RegisterEntry` | `key` (`DocKey`), `fecha_emision`, `moneda`, `base`, `igv`, `total`, `ruc_contraparte`, `razon_social_contraparte` |

## 3. Functions

```python
async def fetch_document(
    cfg: SunatConfig, key: DocKey, kinds: frozenset[FileKind] = frozenset({FileKind.pdf}),
    *, client: httpx.AsyncClient | None = None,
) -> Fetched

async def lookup_ruc(cfg: SunatConfig, ruc: str, *, client=None) -> Taxpayer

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
- On Perunio, tipo `"09"` raises `InvalidKey`: it doesn't serve guías.
- `lookup_ruc` validates the RUC check digit before any network call.
- `exchange_rate` returns SUNAT's published rate (the one used for tax purposes). For a day with no publication
  (weekend, holiday) it returns the latest earlier one and says so in `published_for`.
- `list_register` lists only; it never returns files (SIRE cannot).
- Every call has a total timeout from `cfg.timeout_seconds` (default 20).

## 4. Errors

One base class `SunatError`. The ERP maps each subclass to a reply or a retry; anything else is a bug. Every error
has two fields:

- `may_have_billed` (bool): the provider may have charged for the request that failed.
- `paid_files` (tuple of `DocFile`): the files already downloaded, and charged, earlier in the same call.

| Error | Meaning | ERP reaction |
| --- | --- | --- |
| `InvalidKey` / `InvalidRuc` | Bad input, caught before any network call | Ask the person to correct it |
| `NotFound` | The source says the document or RUC does not exist | Tell the person, no retry |
| `ProviderUnavailable` | Every enabled provider failed or timed out; `retry_after` seconds or None | Retry later as a job |
| `QuotaExhausted` | Perunio has no credits and no other provider is enabled | Tell the admin |
| `AuthFailed` | A credential was rejected (Perunio key, SOL user) | Tell the admin, stop retrying |
| `SourceChanged` | A response no longer matches the expected shape (the undocumented SOL endpoint moved) | Tell the admin, stop retrying |

## 5. Config

`SunatConfig` (frozen): `providers`, `sol_enabled` (default False), `perunio_api_key`, `sol_ruc`, `sol_user`,
`sol_password` (all `SecretStr` or None), `timeout_seconds`. The ERP builds it from its secret store; this library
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
2. The RUC and anexo source (SUNAT's padrón, an official API, or Perunio), and whether `establishments` can be filled
   without a SOL login. Checked 2026-12-01: Perunio's API has no taxpayer lookup. SUNAT publishes
   `padron_reducido_ruc.zip` (396 MB zipped; name, status and address) and `padron_reducido_local_anexo.zip`
   (14 MB zipped; branches).
3. Registering a new anexo is a later addition (rare; see the ERP platform plan, catalog notes).

Changelog:

- 2026-11-30: first version (fetch by key, RUC and anexo lookup, exchange rate, registers).
- `v0.1.0` (2026-12-01): fetch only, through Perunio. `lookup_ruc` (with `Taxpayer` and `Establishment`),
  `exchange_rate`, `list_register` (with their types) and the SOL provider are not in it. `lookup_ruc` waits because
  Perunio has no taxpayer lookup, the library can't download the 396 MB padrón per lookup, and it keeps no files. A
  later phase decides who downloads and indexes it. Adds `may_have_billed` and `paid_files` (§4) and the
  `fetch_document` details in §3.
- `v0.1.0`: `may_have_billed` is True for any 5xx.

## 8. Proposed changes (not agreed yet)

Proposed by this repo on 2026-12-01, from the review of `v0.1.0`. Until the ERP coordinator accepts them, §1 to §5
stand as written. Each one describes what `v0.1.0` already does.

1. §4, `ProviderUnavailable`: don't retry automatically when `may_have_billed` is True (any 5xx, a timeout after
   connecting, an unusable file), or the same download may be paid twice. Retry as a job only when it is False.
2. §4, `InvalidKey`: also raised after a request, when Perunio answers 400 (`SOLICITUD_INVALIDA` or
   `NO_DESCARGABLE`). With `NO_DESCARGABLE` the key can be right and the file still not downloadable.
3. §4, `AuthFailed`: also a missing or malformed API key (no request is made), SOL two-factor login, and any 403
   other than an exhausted quota.
4. §4, `SourceChanged`: any answer that is neither the file asked for nor a known error, from Perunio too, not only
   a moved SOL endpoint.
5. §4, outside `SunatError`: `DocKey` raises pydantic's `ValidationError` for a wrong Python type or `modo`;
   `fetch_document` raises `ValueError` for empty or unknown `kinds`, or `providers` without `"perunio"`.
6. §3: a cancelled call raises `CancelledError` and loses `paid_files`, which may have been charged. Rely on
   `cfg.timeout_seconds`, not on an outer timeout.
7. §1: a `client` the caller passes must have no default headers or cookies that hold credentials.

