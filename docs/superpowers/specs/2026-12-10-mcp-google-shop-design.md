# mcp-google-shop – lesetilgang til Merchant Center og GA4

**Status:** Godkjent
**Dato:** 2026-12-10

## Mål

Claude skal kunne lese Google Merchant Center og GA4 for nettbutikken gjennom FlodeMCP
(tiny-metamcp). Pakken følger mønsteret fra `mcp-steamapi`: stdio, console script med samme navn
som pakken, og hemmeligheter bare fra env.

**Ikke mål:** skriving til Google (insert, update, delete, patch), registrering av GCP-prosjektet
og støtte for OAuth-brukere.

## Alternativer

| Alternativ | Vurdering |
|---|---|
| **`httpx` + `google-auth` mot REST (valgt)** | Ett klientmønster for begge API-ene, og full kontroll på hvilke kall som er mulige |
| Googles klientbiblioteker | Drar inn gRPC og gir to klientmønstre for noen få endepunkter |
| FlodeMCP `proxy` mot Googles Merchant-MCP | Sender et fast token, men Google-tokens går ut etter ca. 1 time. Tjenesten er alfa, har skrivende verktøy uten lesemodus og dekker ikke GA4 |
| Googles `analytics-mcp` for GA4 | Krever nøkkelen som fil, ikke env-streng. Har flere verktøy (sanntid, trakt, attribusjon) og kan vurderes senere |

## Valg

- **Versjoner:** Merchant API `v1` (products, accounts, reports, issueresolution) og GA4 Data API
  `v1beta`. Kontrollert mot Googles discovery-dokumenter 2026-12-10.
- **Lesesperre:** scopet `content` gir også skrivetilgang, og det finnes ingen lese-variant. Klienten
  har derfor en fast liste over tillatte kall: GET på navngitte stier, pluss POST til
  `reports:search` og `:runReport`. Alt annet avvises før et token hentes.
- **Nøkkel:** `GOOGLE_SERVICE_ACCOUNT_JSON` som base64 eller rå JSON. Base64 anbefales, fordi
  env-feltet i tiny-metamcp sitt webgrensesnitt deler på komma. Feilmeldinger gjengir aldri innholdet.
- **Token:** `google-auth` er synkront, så fornying kjører i en egen tråd bak en lås.
- **Produktstatus:** `get_product_status_summary` bruker `aggregateProductStatuses` (antall per
  problem og destinasjon). `list_product_issues` går gjennom produktene og viser hvilke varer som er
  rammet.
- **Feil:** forventede feil arver fra `ToolError`. Nyere versjoner av MCP-SDK-en skjuler meldingen i alle
  andre unntak, og da ville hintene aldri nådd brukeren.

## Forutsetning utenfor pakken

Merchant API avviser alle kall fra et GCP-prosjekt som ikke er registrert mot Merchant Center-kontoen
(`developerRegistration:registerGcp`, krever Admin). Klienten gir et tydelig hint når det skjer.
