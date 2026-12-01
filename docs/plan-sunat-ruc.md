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

This changes `lookup_ruc`'s signature in contract §3. Step 2 proposes it in §8. **Steps 8 and 9 wait for the ERP
coordinator's answer.**

**Not verified yet:** SUNAT's download page gives only the two links. Everything about the layouts comes from
third-party code: `|` delimiter, latin-1, a header line, `-` for an empty value, and these RUC columns: RUC, name,
estado, condición de domicilio, ubigeo, tipo de vía, nombre de vía, código de zona, tipo de zona, número, interior,
lote, departamento, manzana, kilómetro. Nothing found describes the anexo file. Step 1 settles it, and wins over this
plan wherever they differ.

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
2. Add frozen models after §2: `Establishment(codigo: str, tipo: str, direccion: str, ubigeo: str | None)` and
   `Taxpayer(ruc: str, razon_social: str, estado: str, condicion: str, direccion_fiscal: str,
   establishments: tuple[Establishment, ...], source: Literal["padron"], fetched_at: AwareDatetime)`.

Cases: both models refuse assignment; `Taxpayer` accepts an empty `establishments`; a naive `fetched_at` raises
`ValidationError`; an unknown `source` raises `ValidationError`; the existing `DocKey` tests still pass.

Test: `uv run pytest -q tests/test_types.py && uv run mypy src`

## Step 4: Read the RUC padrón `[worker]`

Files: `src/mk_sunat/padron.py`, `tests/test_padron.py`.

1. `Contribuyente`, a frozen slotted dataclass with one `str` field per column of Step 1's facts, in file order.
2. `leer_padron_ruc(archivo: IO[bytes]) -> Iterator[Contribuyente]`: stdlib `zipfile` and a streaming latin-1 text
   reader. Never read the whole member into memory. Fields are stripped, and `-` becomes `""`.
3. A private line reader, which Step 5 reuses, enforces the untrusted-input limits, as module constants set to about
   four times Step 1's measurements: uncompressed size (checked from the zip entry and again while reading) and line
   length (never read an unbounded line).
4. Raise `SourceChanged`, with a message that never quotes file content, for: not a zip, zero or several members, an
   encrypted member, a limit exceeded, an empty member, a header other than the expected one, a wrong field count, a
   RUC that isn't 11 ASCII digits, and a bad CRC or truncated data. Chain no exception that carries file content.
   Don't check the RUC check digit: the file is the source.
5. Nothing is extracted to disk, and nothing is logged per row.

Cases (limits patched small): two rows give two `Contribuyente` with latin-1 `Ñ` intact; `-` gives `""`; padding is
stripped; each item of point 4 raises `SourceChanged`; an exception's text holds no field value from the fixture; a
bad CRC raises while iterating, not a silent short result.

Test: `uv run pytest -q tests/test_padron.py && uv run mypy src`

## Step 5: Read the anexo padrón `[worker]`

Files: `src/mk_sunat/padron.py`, `tests/test_padron.py`.

1. `LocalAnexo`, a frozen slotted dataclass with one `str` field per anexo column of Step 1's facts (Step 1 writes
   the field list here).
2. `leer_padron_anexo(archivo: IO[bytes]) -> Iterator[LocalAnexo]`, with the same reader, cleaning, limits and
   errors as Step 4.

Cases: two rows of the same RUC give two `LocalAnexo`; `-` gives `""`; a wrong header (the RUC file's) raises
`SourceChanged`; a wrong field count raises `SourceChanged`.

Test: `uv run pytest -q tests/test_padron.py && uv run mypy src`

## Step 6: Compose the address `[worker]`

Files: `src/mk_sunat/padron.py`, `tests/test_padron.py`.

1. `componer_direccion(...) -> str`, taking a `Contribuyente` (and, if Step 1 shows the same address columns, a
   `LocalAnexo`). Parts in this order, each skipped when its value is empty, joined by one space:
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
and the counts must match Step 1's. Memory must stay flat (under 200 MB). Record the figures here; a failure is a bug
in Steps 4 to 6, fixed with a synthetic test first. Then delete `.secrets/padron/`.

Test: `uv run pytest -q tests/test_padron.py`, and `git status --short` shows only this plan.

## Step 8: `lookup_ruc` `[worker]`

**Gate:** run only when the ERP coordinator has accepted Step 2's proposal, or the owner says to go ahead. Otherwise
stop and say so. If the answer changed the shape, amend this step first.

Files: `src/mk_sunat/lookup.py`, `tests/test_lookup.py`.

1. `PadronMatch`, a frozen dataclass: `contribuyente: Contribuyente`, `locales: tuple[LocalAnexo, ...]`,
   `descargado_at: datetime`. `PadronSource`, a `Protocol` with `async def buscar(self, ruc: str) -> PadronMatch |
   None`; its docstring says the rows must come from a fully read download.
2. `async def lookup_ruc(cfg, ruc, *, source) -> Taxpayer`: check `is_valid_ruc` first (`InvalidRuc`, no call to the
   source). Call the source under `asyncio.timeout(cfg.timeout_seconds)`; a timeout is `ProviderUnavailable`. `None`
   is `NotFound`. Other errors of the source pass through.
3. Map the match: `ruc`, name, estado and condición from the row, `direccion_fiscal` from `componer_direccion`,
   `establishments` from `locales` with the mapping Step 1 writes here, an empty ubigeo as `None`, `source="padron"`,
   `fetched_at=descargado_at`. A match for another RUC, or a naive `descargado_at`, raises `ValueError`.
4. No message or log holds a RUC or a name.

Cases (a fake source): a full match gives the expected `Taxpayer`; no locales gives empty `establishments`; a wrong
check digit raises `InvalidRuc` and the source is never called; `None` raises `NotFound`; a slow source raises
`ProviderUnavailable`; another RUC's match and a naive date raise `ValueError`; a source's own `RuntimeError` passes
through.

Test: `uv run pytest -q tests/test_lookup.py && uv run mypy src`

## Step 9: Publish the surface and release notes `[inline: public API, README and contract changelog]`

**Gate:** as Step 8.

Files: `src/mk_sunat/__init__.py`, `tests/test_package.py`, `README.md`, `docs/contract-erp.md`, `uv.lock`.

1. Export `lookup_ruc`, `leer_padron_ruc`, `leer_padron_anexo`, `PadronSource`, `PadronMatch`, `Contribuyente`,
   `LocalAnexo`, `Taxpayer` and `Establishment`. Version `0.2.0`.
2. README: how the caller downloads, reads off the event loop, replaces its rows only after a clean end, and looks up.
3. Contract: move the accepted §8 items into §1 to §4 as agreed, add the `v0.2.0` changelog entry to §7, and close
   open item 2.

Cases: `__version__` and the installed version are `"0.2.0"`; every exported name imports from `mk_sunat`.

Test: `uv run pytest -q --cov && uv run ruff check . && uv run ruff format --check . && uv run mypy src && uv build`

## Release (the ERP coordinator, not a lane step)

When this plan's PR is merged, the coordinator tags that `main` commit `v0.2.0`. Nothing is published to PyPI.
