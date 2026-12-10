# mcp-google-shop

MCP-server som gir **lesetilgang** til Google Merchant Center (Merchant API v1) og Google Analytics 4
(GA4 Data API v1beta) med en tjenestekonto.

## Env-variabler

| Variabel | Påkrevd | Innhold |
|---|---|---|
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Ja | Hele nøkkelfilen til tjenestekontoen, som base64 (anbefalt) eller rå JSON |
| `MERCHANT_ACCOUNT_ID` | Nei | Standard konto-ID i Merchant Center. Kan overstyres med `account_id` i hvert kall |
| `GA4_PROPERTY_ID` | Nei | Standard property-ID i GA4 (bare tall, ikke `G-...`). Kan overstyres med `property_id` |

Nøkkelen kan bare settes i env, ikke som argument. Da havner den ikke i prosesslisten.

## Oppsett hos Google

1. Slå på **Merchant API** og **Google Analytics Data API** i GCP-prosjektet.
2. Gi tjenestekontoen tilgang i Merchant Center. Rapportene krever «Resultater og statistikk».
3. Gi tjenestekontoen rollen **Leser** på GA4-propertyen.
4. Registrer GCP-prosjektet mot Merchant Center-kontoen én gang. Det krever Admin, og serveren kan ikke
   gjøre det. Uten registrering avviser Google alle kall til Merchant API, også lesing. Se
   [Googles veiledning](https://developers.google.com/merchant/api/guides/quickstart/registration).

## Oppsett i FlodeMCP (tiny-metamcp)

Lag base64-verdien i din egen terminal:

```bash
base64 -w0 nøkkel.json
```

Legg til serveren i webgrensesnittet:

| Felt | Verdi |
|---|---|
| Type | `pypi` |
| Package | `git+https://github.com/bjafl/mcp-tools#subdirectory=packages/mcp-google-shop` |
| Args | `mcp-google-shop` |
| Env | `GOOGLE_SERVICE_ACCOUNT_JSON=<base64>, MERCHANT_ACCOUNT_ID=<tall>, GA4_PROPERTY_ID=<tall>` |
| Visibility | `private` |

- Bruk base64. Env-feltet deler på komma, så rå JSON blir ødelagt.
- Ikke send nøkkelen gjennom `add_server` eller `edit_server` i en samtale. Da havner den i samtaleloggen.
- `edit_server` med `env` erstatter alle variablene, også nøkkelen.

## Verktøy

| Verktøy | Beskrivelse |
|---|---|
| `list_products` | Produkter med pris, lagerstatus og status per destinasjon |
| `get_product` | Ett produkt med alle attributter, statuser og problemer |
| `get_product_status_summary` | Antall godkjente og avviste per destinasjon, og antall produkter per problem |
| `list_product_issues` | Hvilke produkter som har problemer, med filter på alvorlighet, destinasjon og kode |
| `get_account_issues` | Problemer på kontonivå |
| `search_reports` | Fri spørring i Merchant Center Query Language (MCQL) |
| `product_performance` | Visninger, klikk og CTR per produkt, for en periode eller per dag |
| `run_report` | Fri GA4-rapport med dimensjoner, metrikker, filter og sortering |
| `get_metadata` | Søk i tilgjengelige GA4-dimensjoner og -metrikker |
| `ecommerce_summary` | Sessions, kjøp og inntekt totalt og per kilde/medium, pluss toppvarer |

## Bare lesing

Scopet Merchant API krever (`content`), gir også skrivetilgang. Klienten har derfor en fast liste over
tillatte kall i `client.py`: navngitte GET-stier, pluss POST til `reports:search` og `:runReport`, som
bare er spørringer. Alt annet avvises før serveren henter et token.

`list_product_issues` leser hele katalogen, opptil 50 sider à maks 1000 produkter, og sier fra hvis den
ikke kom gjennom alt.

## Utvikling

```bash
uv --directory packages/mcp-google-shop run pytest
uv --directory packages/mcp-google-shop run ruff check .
uv --directory packages/mcp-google-shop run ruff format --check .
```

Testene bruker mockede HTTP-svar og gjør ingen kall til Google.
