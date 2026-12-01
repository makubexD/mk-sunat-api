# mk-sunat-api

A standalone Python library for SUNAT (Peru's tax authority). Its scope, delivered by the phases in
`docs/plan-sunat.md`:

- downloading invoice files;
- the SIRE purchase and sales registers;
- RUC and anexo lookup;
- the exchange rate of the day;
- issuing invoices, guías and credit notes.

Its first consumer is `mk-invoice-erp`, which uses it through a port. This repo imports nothing from any application.

- **Roadmap:** `docs/plan-sunat.md`. Each phase gets its own `docs/plan-sunat-<phase>.md`.
- The library is Python. **This repo is public:** everything committed, commit messages and PR text included, is
  visible to anyone.
- **Contract with the ERP:** the ERP's coordinator owns the port it consumes, and sends it here as
  `docs/contract-erp.md`. If code and contract disagree, stop and say so; don't change the contract on your own.

## Commands

Everything runs through `uv`. Never call `pytest`, `ruff` or `mypy` bare, and never use `pip`.

```bash
uv run pytest -q tests/test_x.py                       # one file while working
uv run ruff check . && uv run ruff format --check .
uv run mypy src
uv run pytest -q --cov                                 # full suite: once, before a PR
```

Add a dependency only when the plan step says so, through the `py-add-package` skill, which vets it first.

Changes reach `main` through a pull request. CI (`.github/workflows/ci.yml`) runs lint, format, types and tests on
Python 3.12 and 3.14. Change a workflow in its own change, never inside a feature PR.

## Design rules

- **Official routes first.** The order is:
  1. Use SUNAT's documented APIs (SIRE, GRE, SEE) and public files (the padrón reducido) when they exist.
  2. Otherwise use a provider's API (Perunio).
  3. Otherwise use SOL portal endpoints or a browser robot. These are unofficial and must sit behind a config switch
     that is off by default.
- **Providers are chosen by config.** The caller never names a concrete adapter. A shared port for a need comes with
  its second provider, not before.
- **Build only what the step asks.** Add no option, parameter or adapter without a caller today, and no abstraction
  before its second real use. Prefer a function to a class, and the standard library to a dependency.
- **Inputs and outputs are typed:** frozen dataclasses inside the library and pydantic models at the edge (SUNAT
  responses, config). Clients, clocks, config and secrets are passed in as arguments, never created inside.
- **Naming:** identifiers are in Spanish where they name a SUNAT concept (`comprobante`, `serie`, `anexo`, `clave`),
  as SUNAT's own API does. Everything else is in English.
- **Issuing:** every issue (invoice, guía, credit note, voiding) is an explicit call that the caller makes after a
  person approves it. The library never issues on its own, never retries an issue blindly, and returns SUNAT's CDR
  as the proof.

## Security

- **Secrets never live in the repo:** clave SOL, the secondary SOL user, the digital certificate and its password,
  provider API keys and tokens. They arrive as arguments from the caller's secret store. Local manual runs read them
  from `.secrets/`, which is gitignored.
- **Logging:** never log a token, a password, a certificate or a full SOL response that carries one.
- **Synthetic data only:** no real RUCs, names, addresses or invoices in code, tests, fixtures or docs. Use
  `2000000000N`-style RUCs and "Ejemplo" companies.
- **Untrusted input:** everything SUNAT or a provider returns. Validate it at the edge and cap its size before
  parsing; zip and XML parsing must refuse oversize input and external entities.

## Tests

- Tests never call SUNAT or a provider. Fake at the HTTP transport (`httpx.MockTransport`) with synthetic payloads
  shaped like the provider's documented answers.
- A live check against SUNAT is its own plan step, marked inline, and runs only with the owner present.
- Every test docstring starts with the requirement or step it proves.
- New behaviour comes with its test in the same change. Never delete, skip or weaken a test to get to green.

## Done means

The step's own test passes; lint, format and types pass; only the files the step names changed; and no new
`# noqa` or `# type: ignore` was added without a reason on the same line.
