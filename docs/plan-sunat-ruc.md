# Plan: phase 2 · RUC and anexo lookup from SUNAT's padrón

Roadmap: `docs/plan-sunat.md`. Contract: `docs/contract-erp.md` (§2 `Taxpayer` and `Establishment`, §3 `lookup_ruc`,
§4 errors). Release: tag `v0.2.0`.

Lane setup: branch `feat/ruc`, already created with this plan. Don't change `.github/workflows/`.

## Design

The padrón is two public zips (396 MB and 14 MB). A lookup can't download them, and contract §1 says the library reads
no files and keeps none. So the work is split:

- **The caller** downloads the zips, opens them, stores the rows in its own database and refreshes them.
- **The library** parses an open binary file the caller passes in, and answers `lookup_ruc` from a `PadronSource` the
  caller implements over its database.

No download function, no index, no database and no new dependency in the library. The padrón is the only source, so
there is no provider port.

This changes `lookup_ruc`'s signature in contract §3. Step 2 proposes it in §8. **The coordinator accepted §8 items
1 to 13 as written** (their session's message, 2026-12-01), and asked for `NotDownloadable` (Step 8).

**Layouts:** measured in Step 1; see the roadmap's Facts. Two owner decisions (2026-12-01):

- The anexo file has no establishment code and no type, so `Establishment.codigo` and `tipo` become `str | None`.
- A line with too many fields is rejoined at `\|` (Step 4). Any other field-count mismatch rejects the whole file.

Rules for every step except 1 and 7: no call to SUNAT, no real data. Fixtures are zips built in the test with
`2000000000N` RUCs and "Ejemplo" names, shaped like Step 1's facts. This repo is public.

## Step 1: Measure the real padrón files `[inline: live check against SUNAT, owner present]`

Files: `docs/plan-sunat.md`, this plan.

1. Check free disk space, then download both zips into `.secrets/padron/` (gitignored). The page
   `https://www.sunat.gob.pe/descargaPRR/mrc137_padron_reducido.html` links the RUC zip on `http://www2.sunat.gob.pe/`.
   Try `https://` first, and record which URL works over TLS.
2. With a throwaway script in the scratchpad that streams each zip, print only: member count and names, compressed and
   uncompressed sizes, the header line, the delimiter, whether lines end in the delimiter, the encoding, the line
   ending, line count, longest line, the number of lines whose field count differs from the header's, and how often
   each column is `-` or empty. **Never print or save a data row.**
3. Anexo file: record its columns, and whether it has a 4-digit establishment code and an establishment type.
4. Add the results to the roadmap's Facts with their date, and set phase 2's row to this plan.
5. Amend Steps 3 to 6 to the real layout. Stop and ask the owner if: some lines have a wrong field count (Step 4
   assumes none); or the anexo file lacks a value §2 needs for `Establishment` (`codigo`, `tipo`).

Test: `git status --short` shows only the two docs, and neither holds a data row.

## Step 2: Propose the contract change `[inline: contract text the ERP codes against]`

Files: `docs/contract-erp.md` (§8 only, marked as not agreed).

Propose, using Step 1's facts:

0. §2: `Establishment.codigo` and `Establishment.tipo` become `str | None`. The padrón's anexo file has neither, so
   they are `None` from `"padron"`, `"0000"` included. It isn't known whether that file repeats the domicilio fiscal.

1. §3: `async def lookup_ruc(cfg, ruc, *, source: PadronSource) -> Taxpayer` replaces `client=None`.
2. §3: `PadronSource.buscar(ruc) -> PadronMatch | None`. A `PadronMatch` holds the taxpayer's row, its anexo rows and
   `descargado_at` (timezone-aware).
3. §3: `leer_padron_ruc(archivo)` and `leer_padron_anexo(archivo)` yield rows from an open zip. They block, so the
   caller runs them off the event loop. A damaged download may fail only after the last row: **commit the new rows
   only when the iterator ends without an error**, and keep the old ones otherwise.
4. §1 stays: the caller downloads, stores and refreshes. Name the URLs, sizes, row counts and update date.
5. §2: `fetched_at` is the padrón's `descargado_at`, not the time of the lookup, so the age of the data shows.
   `source` is `"padron"`. State what `establishments` and `direccion_fiscal` hold, and when they are empty.

Also update §7 open item 2 to point at the proposal.

Test: `git diff --stat` shows only `docs/contract-erp.md`, and §1 to §5 are unchanged.

## Step 3: Taxpayer types and a shared RUC check `[worker]`

Files: `src/mk_sunat/types.py`, `tests/test_types.py`.

1. Rename `_is_valid_ruc` to `is_valid_ruc`, with a one-line docstring. Don't add a second check anywhere.
2. Add frozen models after §2, as Step 2 proposes: `Establishment(codigo: str | None, tipo: str | None, direccion: str, ubigeo: str | None)` and
   `Taxpayer(ruc: str, razon_social: str, estado: str, condicion: str, direccion_fiscal: str,
   establishments: tuple[Establishment, ...], source: Literal["padron"], fetched_at: AwareDatetime)`.

Cases: both models refuse assignment; `Establishment` accepts `None` for `codigo` and `tipo`; `Taxpayer` accepts an empty `establishments`; a naive `fetched_at` raises
`ValidationError`; an unknown `source` raises `ValidationError`; the existing `DocKey` tests still pass.

Test: `uv run pytest -q tests/test_types.py && uv run mypy src`

## Step 4: Read the RUC padrón `[worker]`

Files: `src/mk_sunat/padron.py`, `tests/test_padron.py`.

Layout: `|` delimiter, LF endings, **every line (header included) ends in `|`**, no BOM. The header is
`RUC|NOMBRE O RAZÓN SOCIAL|ESTADO DEL CONTRIBUYENTE|CONDICIÓN DE DOMICILIO|UBIGEO|TIPO DE VÍA|NOMBRE DE VÍA|CÓDIGO DE ZONA|TIPO DE ZONA|NÚMERO|INTERIOR|LOTE|DEPARTAMENTO|MANZANA|KILÓMETRO|`
(15 columns).

1. `Contribuyente`, a frozen slotted dataclass of `str` fields in file order: `ruc`, `razon_social`, `estado`,
   `condicion`, `ubigeo`, `tipo_via`, `nombre_via`, `codigo_zona`, `tipo_zona`, `numero`, `interior`, `lote`,
   `departamento`, `manzana`, `kilometro`.
2. `leer_padron_ruc(archivo: IO[bytes]) -> Iterator[Contribuyente]`: stdlib `zipfile`, streaming, one line at a time.
   Never read the whole member into memory. Decode `cp1252` with `errors="replace"`. Compare the header after
   stripping outer whitespace. Each line must end in `|`; drop that one, then split. Fields are stripped, and a field
   that is exactly `-` becomes `""`.
3. A line with more fields than the header: going left to right, while there are too many, join a field ending in
   `\` to the next one, with `|` in place of the `\`. If the count still differs, it is a wrong field count. A line
   with the right count is never joined, even if a field ends in `\`.
4. Skip a row whose RUC isn't 11 ASCII digits (the real file has one). More than 100 skipped rows (a constant) is a
   damaged file. Don't check the RUC check digit: the file is the source.
5. A private line reader, which Step 5 reuses, takes the header, the size cap and the row layout from its caller, and
   enforces the untrusted-input limits as module constants: uncompressed size 6_400_000_000 bytes for this file
   (checked from the zip entry and again while reading) and 1024 bytes per line (never read an unbounded line).
6. Raise `SourceChanged`, with a message that never quotes file content, for: not a zip, zero or several members, an
   encrypted member, a limit exceeded, an empty member, a header other than the expected one, a line without the
   final `|`, a wrong field count, too many skipped rows, and a bad CRC or truncated data. Chain no exception that
   carries file content.
7. Nothing is extracted to disk, and nothing is logged per row.

Cases (limits patched small): two rows give two `Contribuyente` with `Ñ` intact; a `0x96` byte gives an en dash and
a `0x81` byte gives U+FFFD; `-` gives `""`; padding is stripped; `A\|B` in a line with one field too many gives
`A|B`, also when the `\` field is followed by an empty one; a field ending in `\` in a line with the right count is
unchanged; an extra field with no `\` raises; one bad RUC is skipped; patched limit of skips exceeded raises; each
item of point 6 raises `SourceChanged`; an exception's text holds no field value from the fixture; a bad CRC raises
while iterating, not a silent short result.

Test: `uv run pytest -q tests/test_padron.py && uv run mypy src`

## Step 5: Read the anexo padrón `[worker]`

Files: `src/mk_sunat/padron.py`, `tests/test_padron.py`.

The header, after stripping (the real one starts with a space), is
`RUC|UBIGEO|TIPO DE VÍA|NOMBRE DE VÍA|CÓDIGO DE ZONA|TIPO DE ZONA|NÚMERO|KILÓMETRO|INTERIOR|LOTE|DEPARTAMENTO|MANZANA|`
(12 columns). The column order differs from the RUC file's.

1. `LocalAnexo`, a frozen slotted dataclass of `str` fields in file order: `ruc`, `ubigeo`, `tipo_via`,
   `nombre_via`, `codigo_zona`, `tipo_zona`, `numero`, `kilometro`, `interior`, `lote`, `departamento`, `manzana`.
2. `leer_padron_anexo(archivo: IO[bytes]) -> Iterator[LocalAnexo]`, with the same reader, cleaning, limits and
   errors as Step 4. Its size cap is 200_000_000 bytes. The real file has 9 rows with a bad RUC, which are skipped.

Cases: two rows of the same RUC give two `LocalAnexo`; a header with a leading space is accepted; `-` gives `""`;
`kilometro` and `interior` land in the right fields; the RUC file's header raises `SourceChanged`; a wrong field
count raises `SourceChanged`; a bad RUC is skipped.

Test: `uv run pytest -q tests/test_padron.py && uv run mypy src`

## Step 6: Compose the address `[worker]`

Files: `src/mk_sunat/padron.py`, `tests/test_padron.py`.

1. `componer_direccion(fila: Contribuyente | LocalAnexo) -> str` (both have the same address columns). Parts in this order, each skipped when its value is empty, joined by one space:
   `{tipo de vía} {nombre de vía}`, `NRO. {número}`, `KM. {kilómetro}`, `MZ. {manzana}`, `LOTE {lote}`,
   `DPTO. {departamento}`, `INT. {interior}`, `{código de zona} {tipo de zona}`.
2. In the two combined parts, an empty half leaves no extra space. The ubigeo is not part of the text.

Cases: all columns `A..` give the full string in the order above; all empty gives `""`; only vía and número gives
`"AV. EJEMPLO NRO. 100"`; only a zone name gives just that name.

Test: `uv run pytest -q tests/test_padron.py && uv run mypy src`

## Step 7: Parse the real files `[inline: live check on real data, owner present]`

Files: this plan.

Run both readers over the zips in `.secrets/padron/` (download again if missing). Print only row counts, seconds, peak
memory, and how many rows give an empty address. No row is printed or saved. Both iterators must end without an error
and, on Step 1's files, yield 18,560,772 and 781,770 rows. Memory must stay flat (under 200 MB). Record the figures here; a failure is a bug
in Steps 4 to 6, fixed with a synthetic test first. Then delete `.secrets/padron/`.

Test: `uv run pytest -q tests/test_padron.py`, and `git status --short` shows only this plan.

Result (2026-12-01, on Step 1's files; peak memory is the whole process):

| File | Rows | Empty address | Seconds | Peak memory |
| --- | --- | --- | --- | --- |
| anexo | 781,770 | 0 | 7.9 | 41 MB |
| RUC | 18,560,772 | 15,830,125 | 249.1 | 41 MB |

## Step 8: `NotDownloadable` `[worker]`

Asked by the ERP coordinator on 2026-12-01, as a follow-up to §8 item 2: a key that is valid but whose file can't be
downloaded must not tell a person to correct it.

Files: `src/mk_sunat/errors.py`, `src/mk_sunat/perunio.py`, `tests/test_errors.py`, `tests/test_perunio.py`.

1. `NotDownloadable(InvalidKey)`: the key may be right, but the provider can't give the file. Callers that catch
   `InvalidKey` still catch it.
2. In `perunio.py`, raise it for `(400, "NO_DESCARGABLE")` and for tipo `"09"` (still before any request).
   `(400, "SOLICITUD_INVALIDA")` stays a plain `InvalidKey`. Messages, `may_have_billed` and `paid_files` don't
   change. Update the docstring's `Raises`.

Cases: `NotDownloadable` is an `InvalidKey` and a `SunatError`; `NO_DESCARGABLE` raises exactly `NotDownloadable`;
`SOLICITUD_INVALIDA` raises exactly `InvalidKey`; tipo `"09"` raises `NotDownloadable` with no request.

Test: `uv run pytest -q tests/test_errors.py tests/test_perunio.py && uv run mypy src`

## Step 9: `lookup_ruc` `[worker]`

**Gate (met):** the ERP coordinator accepted §8 items 1 to 13 as written (2026-12-01).

Files: `src/mk_sunat/lookup.py`, `tests/test_lookup.py`.

1. `PadronMatch`, a frozen dataclass: `contribuyente: Contribuyente`, `locales: tuple[LocalAnexo, ...]`,
   `descargado_at: datetime`. `PadronSource`, a `Protocol` with `async def buscar(self, ruc: str) -> PadronMatch |
   None`; its docstring says the rows must come from a fully read download.
2. `async def lookup_ruc(cfg, ruc, *, source) -> Taxpayer`: check `is_valid_ruc` first (`InvalidRuc`, no call to the
   source). Call the source under `asyncio.timeout(cfg.timeout_seconds)`; a timeout is `ProviderUnavailable`. `None`
   is `NotFound`. Other errors of the source pass through.
3. Map the match: `ruc`, name, estado and condición from the row, `direccion_fiscal` from `componer_direccion`,
   `establishments` from `locales` in their order (`codigo=None`, `tipo=None`, `direccion` from `componer_direccion`),
   a ubigeo that isn't 6 ASCII digits as `None`, `source="padron"`,
   `fetched_at=descargado_at`. A match for another RUC, or a naive `descargado_at`, raises `ValueError`.
4. No message or log holds a RUC or a name.

Cases (a fake source): a full match gives the expected `Taxpayer`; no locales gives empty `establishments`; a wrong
check digit raises `InvalidRuc` and the source is never called; `None` raises `NotFound`; a slow source raises
`ProviderUnavailable`; another RUC's match and a naive date raise `ValueError`; a source's own `RuntimeError` passes
through.

Test: `uv run pytest -q tests/test_lookup.py && uv run mypy src`

## Step 10: Publish the surface and release notes `[inline: public API, README and contract changelog]`

**Gate (met):** as Step 9.

Files: `src/mk_sunat/__init__.py`, `tests/test_package.py`, `README.md`, `docs/contract-erp.md`, `uv.lock`.

1. Export `lookup_ruc`, `leer_padron_ruc`, `leer_padron_anexo`, `PadronSource`, `PadronMatch`, `Contribuyente`,
   `LocalAnexo`, `Taxpayer`, `Establishment` and
   `NotDownloadable`. Version `0.2.0`.
2. README: `NotDownloadable` in the errors table; how the caller downloads, reads off the event loop, replaces its rows only after a clean end, and looks up.
3. Contract: move the accepted §8 items 1 to 13 into §1 to §4 as written, add `NotDownloadable` to §3 and §4 (the
   coordinator's follow-up to item 2), empty §8, add the `v0.2.0` changelog entry to §7, and close open item 2.

Cases: `__version__` and the installed version are `"0.2.0"`; every exported name imports from `mk_sunat`.

Test: `uv run pytest -q --cov && uv run ruff check . && uv run ruff format --check . && uv run mypy src && uv build`

## Before the first push (in the finish)

Asked by the ERP coordinator's session on 2026-12-01. This repo is public, so scan `git log -p origin/main..feat/ruc`,
commit messages included, for:

- 11-digit values other than the `2000000000N`-style placeholders;
- added pipe-delimited rows with real-looking data;
- company names other than "Ejemplo" ones.

If anything is unclear, don't push: tell the owner.

## Release (the ERP coordinator, not a lane step)

When this plan's PR is merged, the coordinator tags that `main` commit `v0.2.0`. Nothing is published to PyPI.
