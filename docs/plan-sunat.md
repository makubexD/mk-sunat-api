# Roadmap: mk-sunat-api

A record of what was decided, measured and left open while exploring how to get documents from SUNAT. Each phase has
its own `docs/plan-sunat-<phase>.md`. The public surface is `docs/contract-erp.md`.

This repo is public: no real RUC, name, address, document number or account detail goes in it.

## Phases

| Phase | Plan | What | Status |
| --- | --- | --- | --- |
| 1 | `docs/plan-sunat-fetch.md` | Fetch a document's files through Perunio; release `v0.1.0` | Done (the ERP coordinator tags `v0.1.0`) |
| 2 | `docs/plan-sunat-ruc.md` | RUC and branch (anexo) lookup from SUNAT's padrón files; release `v0.2.0` | Done (the ERP coordinator tags `v0.2.0`) |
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

## Facts: the padrón files (measured 2026-12-01)

- Both download over HTTPS from `https://www.sunat.gob.pe/descargaPRR/` as `padron_reducido_ruc.zip` and
  `padron_reducido_local_anexo.zip`. The RUC zip, which SUNAT's page links on `www2.sunat.gob.pe`, is also there over
  HTTPS. Both were last modified that same day; how often they change wasn't measured.
- Each zip holds one unencrypted `.txt` of the same name. RUC: 396 MB zipped, 1,585,058,683 bytes unzipped,
  18,560,773 data lines, longest 225 bytes. Anexo: 14 MB zipped, 50,666,761 bytes unzipped, 781,779 data lines,
  longest 103 bytes.
- `|` delimiter, LF endings, every line ends in `|`, a header line, no BOM. The anexo header starts with a space.
- Single-byte Windows-1252, not UTF-8: some bytes are in `0x80`-`0x9f`, a few of them undefined there (`0x81`,
  `0x8d`). A very few lines are valid UTF-8 inside the same file.
- An empty value is `-`; a few fields are truly empty. Some values are padded with spaces.
- RUC columns (15): RUC, name, estado, condición de domicilio, ubigeo, tipo de vía, nombre de vía, código de zona,
  tipo de zona, número, interior, lote, departamento, manzana, kilómetro. Most rows have no address (ubigeo is `-` in
  15.8 million).
- Anexo columns (12): RUC, ubigeo, tipo de vía, nombre de vía, código de zona, tipo de zona, número, kilómetro,
  interior, lote, departamento, manzana. **No establishment code and no establishment type.** Every row has a ubigeo
  value.
- 5 RUC lines have one field too many; in each, a value holds `\|`. No anexo line has a wrong field count.
- The first field isn't 11 digits in 1 RUC line and 9 anexo lines.

## Left from phase 2 (review, 2026-12-01)

For the ERP coordinator to decide, since each adds to the contract:

- List the fields of `Contribuyente`, `LocalAnexo` and `PadronMatch` in §2, and say they are frozen dataclasses.
- Say which `descargado_at` to pass when the two zips were refreshed at different times (the older one is the safe
  choice).
- Say in §3 that the readers raise `SourceChanged` after more than 100 rows without a RUC.

Not built, all low severity:

- Cap the zip's own size before opening it: `zipfile` reads the whole index before the one-file check.
- A `SourceChanged` raised mid-file keeps the current row in its traceback frames, which an error tracker that records
  local variables would upload.
- Text fields from the padrón may hold control characters.
- The guía message still says "invalid tipo", though the error is now `NotDownloadable`.
- The new compression limit (20 to 1) has not been run on the real files. The sizes above give about 4 to 1.

## Open questions

- Does `modo` 1 work for documents issued in the SOL portal?
- Can a SUNAT token be obtained without a browser, and does a secondary SOL user work?
- Digital certificate status and OSE designation. Both matter only if emission is built.
