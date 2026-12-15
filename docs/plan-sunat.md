# Roadmap: mk-sunat-api

A record of what was decided, measured and left open while exploring how to get documents from SUNAT. Each phase has
its own `docs/plan-sunat-<phase>.md`. The public surface is `docs/contract-erp.md`.

This repo is public: no real RUC, name, address, document number or account detail goes in it.

## Phases

| Phase | Plan | What | Status |
| --- | --- | --- | --- |
| 1 | `docs/plan-sunat-fetch.md` | Fetch a document's files through Perunio; release `v0.1.0` | Done (the ERP coordinator tags `v0.1.0`) |
| 2 | `docs/plan-sunat-ruc.md` | RUC and branch (anexo) lookup from SUNAT's padrón files; release `v0.2.0` | Done (the ERP coordinator tags `v0.2.0`) |
| 3 | — | Exchange rate of the day | Built 2026-12-14; the owner's live check before the tag is open (below) |
| 4 | `docs/plan-sunat-sire.md` | SIRE purchase and sales registers, `v0.3.0` | Done on synthetic data (the ERP coordinator tags `v0.3.0`); **not tried against SUNAT**: the live check is open (below) |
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

Not built, all low severity:

- Cap the zip's own size before opening it: `zipfile` reads the whole index before the one-file check.
- A `SourceChanged` raised mid-file keeps the current row in its traceback frames, which an error tracker that records
  local variables would upload.
- Text fields from the padrón may hold control characters.
- The guía message still says "invalid tipo", though the error is now `NotDownloadable`.
- The new compression limit (20 to 1) has not been run on the real files. The sizes above give about 4 to 1.

## Phase 3: exchange rate (built 2026-12-14)

The ERP coordinator resumed it. Built as agreed below: option A, on by default, the strict date rule.

- SUNAT's own home page script fetches `a/txt/tipoCambio.txt`, so the source is on by default.
- Measured once: on Monday 2026-12-14 about 21:45 in Lima the file read `14/12/2026|3.466|3.471|`.
- Not measured: when the date moves to the next day, weekends, holidays.
- Still owed before a tag: the live check with the owner present (item 4).
- Past dates need another source (option B, C or D). Nothing here reads one.

The text below is the plan and research from before it resumed.

### Postponed 2026-12-01

The ERP coordinator postponed it: nothing calls `exchange_rate` yet, the quotation feature that will use it must work
without it, and this repo adds nothing without a caller. It resumes when the coordinator says that feature is being
planned. **No SUNAT calls until then.** There is no phase 3 plan, and `docs/contract-erp.md` has no phase 3 change.

### Research (2026-12-01)

No documented, stable official source was found. No call to SUNAT was made. **We have not checked the claims marked
"third party".**

- SUNAT API: our web searches found no documented rate lookup. The
  [SIRE manual](https://cpe.sunat.gob.pe/sites/default/files/2026-06/Manual%20del%20servicio%20API%20del%20Registro%20de%20Ventas%20e%20Informaci%C3%B3n%20Electr%C3%B3nica.%20v30.pdf),
  seen only in a search summary, covers rates in a taxpayer's own filings.
- Perunio: we read a
  [GitHub copy of its API spec](https://github.com/nmitic/perunio-api-sdk) (version 1.0.0; who owns the repo isn't
  confirmed). Its file download path matches the one this library calls, and it has no exchange rate endpoint.
  Perunio's website answered 429 to our research tool, so its web tool wasn't looked at.

| Option | Source | What is known |
| --- | --- | --- |
| A | SUNAT's public file `https://www.sunat.gob.pe/a/txt/tipoCambio.txt` | Third party: one line, `date\|compra\|venta\|`, and no login is described; [one project](https://github.com/fmarinoa/exchange-rate) says it is undocumented and can change without notice; [comments on a gist](https://gist.github.com/juanpablocs/b64c5c6461324556023ccac9cba2977d) report it working in March and September 2026. No official specification was found |
| B | SUNAT's consultation web page | Unofficial, so off by default. Whether it has a captcha or shows past dates is unknown |
| C | The central bank's (BCRP) data | The SBS rate, not SUNAT's listing, so dates may need mapping. Third party ([project](https://github.com/rmm-01/tipo-cambio-pe)): it is some days late. BCRP answered 403 to our research tool |
| D | A provider with a key, such as Migo | Third party: [its docs](https://docs.migo.pe/v2/tipo-de-cambio/tipo-de-cambio-sunat) show lookups by date and history. The price wasn't checked |

Rate date, third party: a [2022 accounting article](https://noticierocontable.com/tipo-de-cambio-sunat-o-sbs/) and the
project under A indicate that SUNAT lists an earlier SBS closing rate. It has not been measured.

### What the ERP asked for

- US dollar in Peruvian soles only (PEN per 1 USD), with both `compra` and `venta`, as positive `Decimal` values
  exactly as published.
- Today is the need, with no history or range call. A past date gets the right rate or `NotFound`, never a newer one.
  A recent window is enough if it is documented.
- `published_for` is defined from a measurement of the official source: which date it lists a rate under, and how
  that relates to the day the rate was set. A search for an earlier publication has a fixed limit that covers long
  holiday weekends.
- A few calls a day at most. The library stores and caches nothing, makes no retry and needs no credential.
- A source that is down raises `ProviderUnavailable` (`may_have_billed` False, `retry_after` if given) within
  `cfg.timeout_seconds`. An unexpected answer raises `SourceChanged`. Never a guessed or cached value.
- `source` is a fixed, documented string. §4 lists the errors. The signature and `ExchangeRate` fields stay.

### Agreed for when it resumes

Apply these then; §1 to §5 of the contract don't change before that.

1. **Source:** option A, only if a live check with the owner present supports it. If it doesn't, bring the options to
   the coordinator again.
2. **On by default** only if SUNAT's own pages link or load the file. Otherwise it is unofficial, behind a switch that
   is off by default; propose the config field in §8.
3. **Strict date rule:** if the check can't tell "no publication" from "not updated yet", return a rate only when the
   file's date equals the requested day, and `NotFound` otherwise. `published_for` then always equals `date`, and the
   ERP leaves its field empty. This changes §3, so propose it in §8.
4. **The live check** covers a weekday and a weekend day, and states what stays unmeasured, holidays included. It must
   show that the file normally carries the current day's date at the times people would ask. If it usually lags,
   option A can't be used: go back to the coordinator.
5. **Future dates:** under the strict rule, the earlier "a future date raises `ValueError`" is dropped: a date the file
   doesn't show is just `NotFound`, no clock is needed and the signature stays. If the check lets the latest-earlier
   rule survive, a future date must still not get an older rate: then add an optional keyword-only clock, proposed in
   §8.

## Phase 4: the SIRE live check (open)

`list_register` was built from third-party copies and notes of SUNAT's manuals; no call to SUNAT was made. The SIRE
has no test environment, so the first check reads the real company's data. Run it only with the owner present, and
commit nothing from it.

### What the owner creates in SOL first

1. **API credentials:** in SOL, Empresas, "Credenciales de API SUNAT", "Gestión Credenciales de API SUNAT". Register
   an application with the URI "MIGE RCE y RVIE - SIRE" and keep the `client_id` and `client_secret`. If the company
   already has an application that another system uses, don't regenerate its secret.
2. **A secondary SOL user** for this library, with only the SIRE consultation options. The exact option names are not
   known to us, and the API can also file a register, so give it nothing that does.
3. **The values** go in `.secrets/` (gitignored): RUC, SOL user, its password, `client_id`, `client_secret`.
4. **A period to read:** a recent closed month with few documents, and what SOL shows for it, to compare.

### What the check must confirm

- The token request, with the username as the RUC followed by the user and no separator, and with a secondary user.
- That the export works for an open and for an already filed period, how long it takes, and its ticket states.
- The header labels and column order of both files, their UTF-8 encoding and one file per ticket.
- That the amounts, credit notes and a USD row match what SOL shows.
- What the rows that can't make a `DocKey` hold (other types, ranges, suppliers without a RUC), and the identity
  document codes.
- What an empty period answers.

## Open questions

- Does `modo` 1 work for documents issued in the SOL portal?
- Can a SUNAT token be obtained without a browser, and does a secondary SOL user work?
- Digital certificate status and OSE designation. Both matter only if emission is built.
