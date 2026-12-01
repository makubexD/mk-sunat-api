# Roadmap: mk-sunat-api

A record of what was decided, measured and left open while exploring how to get documents from SUNAT. Each phase has
its own `docs/plan-sunat-<phase>.md`. The public surface is `docs/contract-erp.md`.

This repo is public: no real RUC, name, address, document number or account detail goes in it.

## Phases

| Phase | Plan | What | Status |
| --- | --- | --- | --- |
| 1 | `docs/plan-sunat-fetch.md` | Fetch a document's files through Perunio; release `v0.1.0` | Done (the ERP coordinator tags `v0.1.0`) |
| 2 | not written | RUC and branch (anexo) lookup from SUNAT's padrón files | Next |
| 3 | not written | Exchange rate of the day | Not started |
| 4 | not written | SIRE purchase and sales registers | Not started |
| 5 | not written | The SOL route as the second provider, off by default | Not started |

## Decisions

- The SUNAT layer is a dedicated project, `mk-sunat-api`, with no imports from any app.
- Lookup order for a file: (1) the caller's own stored copy, (2) the Perunio API, (3) straight from SUNAT.
- PDF only by default. XML and CDR are optional.
- On demand, one document at a time. No download of whole periods.
- The caller supplies the full key of the document (issuer RUC, type, serie, number), so no search step is needed.
- Emission (factura, guía de remisión, voiding) is not planned yet.

## Facts (measured 2026-11-29)

- Perunio is a hosted wrapper over SUNAT. It only downloads; no emission was found. Its listing calls are free; each
  downloaded file counts against the plan.
- For the same document, Perunio and SUNAT returned a PDF of the same size and generator. Perunio was slower (about
  1.7 s against 0.3 to 0.5 s).
- The SOL page "Consulta de Comprobante de Pago" (menu code 11.38.1.1.1) calls
  `GET https://api-cpe.sunat.gob.pe/v1/contribuyente/consultacpe/comprobantes/{ruc}-{tipo}-{serie}-{numero}-{modo}`.
  It returns JSON with the comprobante data. Adding `/01`, `/02` or `/03` returns JSON
  `{ nomArchivo, valArchivo }`, where `valArchivo` is a base64 zip holding the PDF, the XML or the CDR.
- `modo` 2 is a comprobante the company received (verified). `modo` 1 is one it issued (from third-party code, not
  verified).
- Auth is `Authorization: Bearer <token>`. The portal keeps the token in `sessionStorage` under `SUNAT.token`. It is an
  RS256 JWT, valid 3,600 s, issued after the clave SOL login. The direct route therefore always needs a SOL login.
- This API is not published by SUNAT. It can change without notice.
- The official SIRE API only lists a period (RCE purchases, RVIE sales). It never returns PDF, XML or CDR.
- An emission proof of concept, outside this repo, had a factura signed with a self-signed certificate accepted by
  SUNAT's test environment. Voiding and the guía are unproven.

## Open questions

- Does `modo` 1 work for documents issued in the SOL portal?
- Can a SUNAT token be obtained without a browser, and does a secondary SOL user work?
- Digital certificate status and OSE designation. Both matter only if emission is built.
