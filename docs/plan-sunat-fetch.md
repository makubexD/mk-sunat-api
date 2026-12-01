# Plan: phase 1 · fetch a document through Perunio

Roadmap: `docs/plan-sunat.md`. Contract: `docs/contract-erp.md` (§2 types, §4 errors, §5 config, `fetch_document`).
Release: tag `v0.1.0`.

Lane setup: branch `feat/fetch` from the updated `origin/main`, before Step 1. No database. CI is already on `main`:
don't change `.github/workflows/` (`pr-ready` refuses such a PR).

**Out of this phase:** `lookup_ruc` (and with it `Taxpayer` and `Establishment`), `exchange_rate`, `list_register`
(and their types), and the SOL provider. Add none of them, not even as stubs.

**Why `lookup_ruc` waits** (checked 2026-12-01): Perunio's API has no taxpayer lookup. SUNAT publishes
`padron_reducido_ruc.zip` (396 MB zipped; the source of name, status and address) and
`padron_reducido_local_anexo.zip` (14 MB zipped; branches). The library can't download the first per lookup, and it
keeps no files. A later phase decides who downloads and indexes them.

Rules for every step: no live call to Perunio or SUNAT, no real data, tests use `httpx.MockTransport`. Nothing reads
outside this repo. This repo is public.

## Step 1: Project scaffold `[inline: new dependencies are vetted with the py-add-package skill]`

Files: `pyproject.toml`, `src/mk_sunat/__init__.py`, `src/mk_sunat/py.typed`, `tests/test_package.py`, `uv.lock`.

1. `pyproject.toml`: name `mk-sunat-api`, `requires-python = ">=3.12"` (no upper bound). Build backend `hatchling`;
   the version is read from `__version__` in `src/mk_sunat/__init__.py`. The wheel packages `src/mk_sunat`.
2. Runtime dependencies, lower bounds only: `httpx>=0.28`, `pydantic>=2.9` (the ERP's own floors). Dev group:
   `pytest`, `pytest-asyncio`, `pytest-cov`, `ruff`, `mypy`.
3. `asyncio_mode = "auto"`; mypy `strict`; coverage source `mk_sunat`, `fail_under = 90`.
4. `__version__ = "0.1.0"`; `py.typed` is empty.

Cases: `mk_sunat.__version__ == "0.1.0"`; `importlib.metadata.version("mk-sunat-api")` equals it.

Test: `uv run pytest -q tests/test_package.py && uv run ruff check . && uv run mypy src && uv build`

## Step 2: Errors `[worker]`

Files: `src/mk_sunat/errors.py`, `tests/test_errors.py`.

1. `SunatError(Exception)`, constructed as `SunatError(message: str = "", *, may_have_billed: bool = False,
   paid_files: tuple[DocFile, ...] = ())`, keeping both as attributes. `DocFile` is imported only under
   `TYPE_CHECKING` (Step 3 defines it).
2. Subclasses: `InvalidKey`, `InvalidRuc`, `NotFound`, `ProviderUnavailable`, `QuotaExhausted`, `AuthFailed`,
   `SourceChanged`. `ProviderUnavailable` also takes `retry_after: int | None = None`.
3. `may_have_billed`: True when the provider may have charged for the request that failed. `paid_files`: files
   already downloaded, and charged, earlier in the same call. `str()` of an error is the message only.

Cases:
- each subclass is a `SunatError`, with `may_have_billed is False` and `paid_files == ()` by default;
- both values passed in are kept;
- `ProviderUnavailable().retry_after is None`; `ProviderUnavailable(retry_after=30).retry_after == 30`;
- `str()` of an error with `paid_files` holds neither a file name nor file bytes (use any stand-in object with a
  recognisable `repr`).

Test: `uv run pytest -q tests/test_errors.py`

## Step 3: Document types `[worker]`

Files: `src/mk_sunat/types.py`, `tests/test_types.py`, and in `src/mk_sunat/errors.py` only remove the
`type: ignore` on the `DocFile` import.

All models are frozen pydantic v2 models.

1. `FileKind(StrEnum)`: `pdf`, `xml`, `cdr`.
2. `DocKey`: `ruc_emisor: str`, `tipo: str`, `serie: str`, `numero: int`, `modo: Literal["recibido", "emitido"]`.
   `serie` is upper-cased before it is checked. A model validator raises `InvalidKey` (which is not a `ValueError`,
   so pydantic lets it through unwrapped), naming the first wrong field, for: `ruc_emisor` not 11 ASCII digits or
   with a wrong check digit; `tipo` not in `01 03 07 08 09`; `serie` not 4 ASCII letters or digits; `numero < 1`.
   A wrong Python type or `modo` stays pydantic's `ValidationError`.
3. RUC check digit: weights `5,4,3,2,7,6,5,4,3,2` over the first 10 digits, sum `s`, `r = 11 - s % 11`; the digit
   is `0` when `r == 10`, `1` when `r == 11`, else `r`.
4. `DocFile`: `kind: FileKind`, `filename: str`, `content: bytes` (left out of `repr`), `sha256: str`.
5. `Fetched`: `key: DocKey`, `files: tuple[DocFile, ...]`, `provider: Literal["perunio", "sol"]`,
   `fetched_at: AwareDatetime`, `credits_left: int | None`.

Cases:
- RUC `20000000001` and `20000000010` are accepted; `20000000002`, `2000000000`, `2000000000a` and 11 non-ASCII
  digits raise `InvalidKey` naming `ruc_emisor`;
- `serie="f001"` is stored as `F001`; `F01`, `F0011` and `F-01` raise `InvalidKey` naming `serie`;
- `tipo="02"` raises `InvalidKey` naming `tipo`; `numero=0` raises it naming `numero`;
- `modo="otro"` raises `ValidationError`;
- assigning a field of any model raises; `repr(DocFile(...))` doesn't hold the content bytes;
- `Fetched` with a naive `fetched_at` raises `ValidationError`.

Test: `uv run pytest -q tests/test_types.py`

## Step 4: `SunatConfig` `[worker:low]`

Files: `src/mk_sunat/config.py`, `tests/test_config.py`.

Frozen pydantic model: `providers: tuple[Literal["perunio", "sol"], ...] = ("perunio", "sol")`,
`sol_enabled: bool = False`, `perunio_api_key`, `sol_ruc`, `sol_user`, `sol_password` (each
`SecretStr | None = None`), `timeout_seconds: float = 20` (greater than 0).

Cases: the defaults above; `timeout_seconds=0` raises `ValidationError`; an unknown provider raises it;
`repr` of a config with a key doesn't hold the key.

Test: `uv run pytest -q tests/test_config.py`

## Step 5: Download one file from Perunio `[worker]`

Files: `src/mk_sunat/perunio.py`, `tests/test_perunio.py`.

`async def download_file(client: httpx.AsyncClient, api_key: SecretStr, key: DocKey, kind: FileKind) ->
tuple[DocFile, int | None]` (the file and the downloads left). This step covers the successful answer; Step 6 the
failures. Until Step 6, a non-200 answer raises `SourceChanged`.

1. `GET https://api.perunio.pe/v1/comprobantes/{registro}/{ruc_emisor}/{tipo}/{serie}/{numero}/{kind}`, `registro`
   being `rce` for `recibido` and `rvie` for `emitido`. Header `Authorization: Bearer <key>` set on the request
   (the client may be the caller's). `follow_redirects=False` on the request. No query parameter: never send
   `reintentos`, and never retry.
2. `tipo == "09"`: raise `InvalidKey` before any request (Perunio doesn't serve guías).
3. Read the body as a stream and stop at more than `MAX_FILE_BYTES = 10 * 1024 * 1024` decoded bytes with
   `SourceChanged(may_have_billed=True)`.
4. A 200 body must look like its kind, after an optional UTF-8 BOM and leading whitespace: `pdf` starts `%PDF-`;
   `xml` starts `<`; `cdr` starts `<` or `PK`. Otherwise, or when empty, `SourceChanged(may_have_billed=True)`.
   Don't parse the file.
5. File name: from `Content-Disposition` (`filename=`, quoted or not), kept only when it matches
   `[A-Za-z0-9._-]{1,120}` and doesn't start with `.`. Otherwise `<ruc>-<tipo>-<serie>-<numero>.<ext>`, `ext` being
   `pdf` or `xml`, and for `cdr` the name `R-<ruc>-<tipo>-<serie>-<numero>.xml` (`.zip` for a `PK` body).
6. `sha256` is the hex digest of the content. Downloads left: header `X-Perunio-Descargas-Restantes` as an int of 0
   or more, else None.

Cases:
- `recibido` → path with `rce`, `emitido` → `rvie`; method, full URL (no query) and bearer header checked;
- exactly one request per call;
- a PDF with a quoted file name and header `7` → that name, the right sha256, `7`;
- header absent, `abc` or `-1` → None;
- names `../x.pdf`, `.hidden`, and no header → the fallback name; the `cdr` fallbacks for XML and `PK` bodies;
- `tipo="09"` → `InvalidKey`, and no request;
- empty body, HTML bytes asked as `pdf`, and a body of `MAX_FILE_BYTES + 1` → `SourceChanged` with
  `may_have_billed`; a body of exactly `MAX_FILE_BYTES` is accepted;
- a 302 to another host → `SourceChanged`, and no second request, also with a client built with
  `follow_redirects=True`.

Test: `uv run pytest -q tests/test_perunio.py`

## Step 6: Perunio failures and the billing flag `[worker]`

Files: `src/mk_sunat/perunio.py`, `tests/test_perunio.py`.

Perunio charges a download only when it succeeds. So `may_have_billed` is False when the request never left, or when
an error status came back; it is True when the request may have reached Perunio and no complete answer was read.

An error body is `{"error": {"codigo": "...", "mensaje": "..."}}`. Read at most 64 KiB of it. Messages carry the
status and the `codigo` only (and the code only when it matches `[A-Z_]{1,60}`): never the body, the key or headers.

| Answer | Error | `may_have_billed` |
| --- | --- | --- |
| 400 `SOLICITUD_INVALIDA` or `NO_DESCARGABLE` | `InvalidKey` | False |
| 401, any code | `AuthFailed` | False |
| 403 `CUOTA_AGOTADA` | `QuotaExhausted` | False |
| 403, any other code | `AuthFailed` | False |
| 404 `COMPROBANTE_NO_ENCONTRADO` | `NotFound` | False |
| 422 `SUNAT_CREDENCIALES_RECHAZADAS` or `SOL_DOBLE_FACTOR` | `AuthFailed` | False |
| 429 | `ProviderUnavailable` with `retry_after` | False |
| any 5xx, whatever the body | `ProviderUnavailable` with `retry_after` | False |
| anything else, including a body that isn't that JSON on a 4xx other than 401, 403 and 429 | `SourceChanged` | False |
| `httpx.ConnectError`, `ConnectTimeout`, `PoolTimeout` | `ProviderUnavailable` | False |
| any other `httpx.HTTPError` before the status arrives | `ProviderUnavailable` | True |
| any `httpx.HTTPError` while reading a 200 body | `ProviderUnavailable` | True |

- An `httpx.HTTPError` while reading an error body keeps that status's row (treat the body as unreadable).
- `retry_after`: the `Retry-After` header as an int of 0 or more, else None.
- Raise with `from None`, so no traceback carries the request and its headers.

Cases: one per table row (401 and 403 also with a non-JSON body → `AuthFailed`; 502 with HTML →
`ProviderUnavailable`; 404 `NO_ENCONTRADO` and 422 `SUNAT_RECHAZO` → `SourceChanged`); `ReadTimeout` before the
status and during a 200 body → billed True; `ConnectTimeout` → False; `Retry-After` of `30`, absent and a date →
30, None, None; for one error, neither the key nor the body's `mensaje` appears in `str(error)` or in the formatted
traceback.

Test: `uv run pytest -q tests/test_perunio.py`

## Step 7: `fetch_document` and the public surface `[worker]`

Files: `src/mk_sunat/fetch.py`, `src/mk_sunat/__init__.py`, `tests/test_fetch.py`.

`async def fetch_document(cfg: SunatConfig, key: DocKey, kinds: frozenset[FileKind] = frozenset({FileKind.pdf}),
*, client: httpx.AsyncClient | None = None) -> Fetched`

1. Before any request: empty `kinds` → `ValueError`; `"perunio"` not in `cfg.providers` → `ValueError` (the only
   provider in this release; `sol` is skipped); `cfg.perunio_api_key` None or empty → `AuthFailed`.
2. Download one file per kind, one after another, in the order `pdf`, `xml`, `cdr`. The first failure ends the call.
3. On a failure, set the error's `paid_files` to the files already downloaded, and raise that same error.
4. The whole call, all files together, runs under `asyncio.timeout(cfg.timeout_seconds)`. When it expires, raise
   `ProviderUnavailable(may_have_billed=True, paid_files=...)`: the library can't tell whether the request left.
   Cancellation from the caller propagates as `CancelledError`.
5. With no `client`, create one for the call (timeout `cfg.timeout_seconds`) and close it, also on failure. A
   caller's client is never closed.
6. Result: `provider="perunio"`, `fetched_at` = now in UTC, `credits_left` from the last download.
7. `__init__.py` exports, in `__all__`: `fetch_document`, `SunatConfig`, `DocKey`, `FileKind`, `DocFile`,
   `Fetched`, the eight error classes and `__version__`. Importing `mk_sunat` opens no file or socket.

Cases:
- default kinds → one `pdf` file, `provider`, an aware `fetched_at`, `credits_left`;
- `{cdr, pdf, xml}` → three requests in the order pdf, xml, cdr; `credits_left` is the third answer's;
- first answer 200 and second 404 → `NotFound` with `paid_files` holding the PDF, and no third request;
- second answer 502 → `ProviderUnavailable`, one paid file, `may_have_billed is False`;
- a handler slower than `timeout_seconds=0.05` on the second file → `ProviderUnavailable`, billed True, one paid
  file;
- cancelling the task → `CancelledError`;
- empty `kinds`, `providers=("sol",)`, and a missing or empty key → their errors, with no request;
- an owned client is closed after success and after failure (patch `httpx.AsyncClient` in `fetch` with a
  recording subclass); a caller's client stays open;
- every name in `__all__` imports.

Test: `uv run pytest -q tests/test_fetch.py`

## Step 8: README and contract changelog `[inline: the contract is what the ERP codes against]`

Files: `README.md`, `docs/contract-erp.md`.

1. `README.md`: what the library does today, install from the git tag, one example with placeholder data, the
   billing rules (`may_have_billed`, `paid_files`, a repeat download is charged again, `X-Perunio-Descargas-
   Restantes` → `credits_left`). No license file is added.
2. Contract: in §4, the two new fields of `SunatError`. In §3, the order of kinds, the total timeout covering all
   files, the first failure ending the call, and tipo `09` → `InvalidKey` on Perunio. In §7, a changelog entry for
   `v0.1.0`: fetch only; `lookup_ruc`, `exchange_rate`, `list_register` and SOL are not in it, with the reason for
   the lookup (above); close open item 1 and keep item 2 open with the two file sizes.

Test: `uv run pytest -q --cov && uv run ruff check . && uv run ruff format --check . && uv run mypy src && uv build`

## Review amendments (finish review, 2026-12-01)

These tighten the steps above and win over them:

- Step 3: `numero` is at most 99999999.
- Step 4: `timeout_seconds` is finite.
- Step 5: the key is set through a per-request `httpx.Auth`. The request sends `Accept-Encoding: identity`; a 200
  with another `Content-Encoding` is `SourceChanged` (billed True) and a compressed error body is unreadable. The
  `Content-Disposition` name is kept only when its extension fits the file.
- Step 6: errors are raised outside the `except`, with no chained httpx error. Any 5xx has `may_have_billed` True
  (the table says False): the owner decided that never paying twice matters most.
- Step 7: unknown `kinds` raise `ValueError`; a key that isn't visible ASCII is `AuthFailed`, before any request.

## Release (the ERP coordinator, not a lane step)

When the coordinator sees this plan's PR merged, it tags that `main` commit `v0.1.0` and pushes the tag. Nothing is
published to PyPI.
