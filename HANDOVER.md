# Handover

Skrevet 12. december 2026. Læs denne fil først, når du eller Claude fortsætter på en ny computer. Detaljerne står i [README.md](README.md).

## Hvor er vi?

relay er færdigt og virker. Alle 8 faser er bygget, og kun én måling mangler: kaos-testen under fuld belastning.

- De 246 tests var grønne i Docker, da vi stoppede.
- relay er prøvet med rigtige modeller gennem OpenRouter: Claude, GPT-backup, streaming og maskering af CPR.
- Læringssiden, der forklarer projektet, virker på computer og mobil.

## Kom i gang på en ny computer

Du skal bruge Git og Docker Desktop.

```bash
git clone https://github.com/KristianMeier/relay-llm-gateway.git
cd relay-llm-gateway
docker compose up -d --build
```

Åbn http://localhost:8080. Det bruger kun falske AI'er, koster ingenting og kræver ingen nøgler.

**Er en port optaget?** Kopiér `.env.example` til `.env`, og vælg andre porte. På den gamle computer brugte vi `RELAY_PORT=8010` og `GRAFANA_PORT=3300`, fordi andre projekter havde 8000 og 3000.

**Rigtige modeller:** `.env` ligger ikke på GitHub, så nøglen skal sættes ind igen:

```bash
OPENROUTER_API_KEY=...        # fra openrouter.ai/settings/keys
RELAY_ADMIN_KEY=...           # find selv på en lang nøgle
RELAY_CONFIG=relay.yaml
```

Med `RELAY_CONFIG=relay.yaml` virker demoerne på læringssiden ikke. Fjern linjen for at få dem tilbage.

## Næste trin

### 1. Kaos-testen (gratis, ca. 10 minutter)

Den skal vise, hvor mange fejl brugerne ser, når den primære AI går ned, mens der kommer 50 beskeder i sekundet. Den har ikke givet et gyldigt tal endnu, fordi computeren lavede for meget andet imens.

Luk alle andre projekter og containere først. Testen kræver [uv](https://docs.astral.sh/uv/) på computeren.

```bash
uv sync
docker compose stop
uv run python scripts/loadtest.py up
uv run python scripts/loadtest.py chaos
uv run python scripts/loadtest.py report
uv run python scripts/loadtest.py down
```

Scriptet venter selv på, at maskinen er rolig, og kasserer kørsler, der var langsomme allerede før nedbruddet. Skriver det `gave up waiting for a quiet machine`, kører der stadig for meget andet.

Kom der et gyldigt tal, skal det ind disse steder:

- [ ] `README.md`: rækken "Kaos-fejlrate under load", status for fase 8, afsnittet "Kaos-testen" og grafen `docs/load-chaos.png`
- [ ] `frontend/src/chapters/Numbers.tsx`: teksten under "Fejl, mens den primære AI var væk" er skrevet ind i hånden og siger, at testen ikke er færdig
- [ ] `docs/load-test.json`: slet `chaos_on_busy_machine`, som er den ugyldige kørsel

Er det en anden computer end sidst, kan tallet ikke sammenlignes direkte med overhead og kapacitet. Kør i så fald også `overhead` og `capacity` igen.

### 2. Tjek OpenRouter-nøglen

- [ ] Der blev brugt ca. 0,48 USD på nøglen, før routing-testen gik i gang. Se på openrouter.ai/activity, om det var dig i et andet projekt. Hvis ikke, så slet nøglen.
- [ ] Nøglerne til OpenRouter og Anthropic er skrevet i en chat. Det sikreste er at lave nye og slette de gamle.

### 3. Idéer, hvis du vil videre

Ingen af dem er nødvendige, og ingen er aftalt.

- **Større besparelse på smart routing.** relay sparer kun 15 %, fordi de svære spørgsmål giver lange svar og udgør 85 % af den store models regning. Prøv lavere `reasoning_effort` eller en billigere model til de svære. Det koster penge at måle (sidst højst 5,23 USD).
- **Mål kapaciteten med SQLite.** De 100 beskeder i sekundet er målt med Postgres.
- **Et kapitel om smart routing på læringssiden.** Det er den eneste store funktion, siden ikke forklarer.
- **Maskering af navne og adresser.** Nu findes kun CPR, e-mail, telefon og kortnumre.

## Godt at vide

- **Databasen er en fil.** `data/relay.db` ligger i Git. Stop Docker, før du committer den, og kør `git pull`, før du starter på en anden computer. Git kan ikke flette to udgaver.
- **Repoet er offentligt.** Nøgler hører kun til i `.env`. Det, rigtige brugere skriver, havner i `data/privat.db`, som ikke er i Git.
- **Tests:** `docker compose run --rm --build test`. De kalder aldrig rigtige AI-tjenester.
- **Nye OpenRouter-konti** må kun lave 20 kald i minuttet pr. model.
- **Regler fra opgaven:** nøgler kun i `.env`, ingen rigtige udbydere i tests, ingen umaskerede personoplysninger i logs, load tests kun mod den falske udbyder. Spørg, før der vælges betalte tjenester eller ændres arkitektur.
