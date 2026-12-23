# Plan: check a document against SUNAT (apiperu)

`validate_document` asks apiperu whether SUNAT has a document with this issuer, type, series, number, date and total.
It only answers; the caller keeps the quota and decides what to do. Downloads stay with Perunio.

This repo is public: fixtures use `2000000000N` RUCs and invented numbers, and no token appears anywhere.

## Design

`async validate_document(cfg, key: DocKey, *, issue_date: date, total: Decimal, client: httpx.AsyncClient | None = None) -> Validation`

- `POST https://api.apiperu.dev/cpe`, `Authorization: Bearer <cfg.apiperu_token>`, `Accept: application/json`.
- Body: `ruc_emisor`, `codigo_tipo_documento` (`key.tipo`), `serie_documento`, `numero_documento` (string),
  `fecha_de_emision` (`YYYY-MM-DD`), `total` (JSON number, two decimals).
- `Validation(estado, codigo)`: `data.comprobante_estado_codigo` `"1"` is `accepted`, `"0"` is `not_found` (SUNAT may
  not have it yet), any other short plain code (1 to 10 ASCII letters or digits) is `unknown`, and anything else is
  `SourceChanged`. `codigo` is the string received.
- No retries, a capped response body, `cfg.timeout_seconds` as the deadline. No error text carries the token or body.

## Step 1: the call, its config and its tests `[worker]`

Files: `src/mk_sunat/validate.py` (new), `src/mk_sunat/config.py` (`apiperu_token: SecretStr | None = None`),
`src/mk_sunat/types.py` (`Validation`), `tests/test_validate.py` (new). Follow `exchange.py` for the client, deadline
and capped read.

Tests, each with `httpx.MockTransport`:

| Case                                                                                               | Expected                                                               |
| -------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------- |
| 200, codigo `"1"`                                                                                  | `accepted`; the request has the URL, headers and six body fields above |
| 200, codigo `"0"`                                                                                  | `not_found`                                                            |
| 200, codigo `"2"`                                                                                  | `unknown`, `codigo == "2"`                                             |
| no token in config                                                                                 | `AuthFailed`, no request made                                          |
| 400                                                                                                | `InvalidKey`                                                           |
| 401, 403                                                                                           | `AuthFailed`                                                           |
| 429                                                                                                | `QuotaExhausted`                                                       |
| 503, timeout, connection error                                                                     | `ProviderUnavailable`                                                  |
| 200 with `success` false, no `data`, non-string codigo, not JSON, oversized body, any other status | `SourceChanged`                                                        |

Test: `uv run pytest -q tests/test_validate.py`

## Step 2: export and document it `[worker]`

Files: `src/mk_sunat/__init__.py` (export `validate_document`, `Validation`), `tests/test_package.py`,
`tests/test_fetch.py` (the `__all__` count goes from 29 to 31), `README.md` (a short section with the call above).

Test: `uv run pytest -q tests/test_package.py tests/test_fetch.py`

## Step 3: review, merge and release `[inline: release, needs the owner's GO]`

Review the diff, merge, then ask the owner before tagging the next minor version. The bot's plan waits for that tag.
