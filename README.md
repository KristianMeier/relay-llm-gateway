# relay

`relay` er en OpenAI-kompatibel API foran OpenRouter, Anthropic, enhver OpenAI-kompatibel udbyder og Ollama. Den gør LLM-kald pålidelige, billigere og sporbare for et team.

**Ny her? Start med læringssiden.** Den forklarer projektet fra bunden på dansk, og du kan selv slukke for en AI-tjeneste, bruge et budget op og kigge ned i databasen:

```bash
docker compose up -d --build      # åbn bagefter http://localhost:8080
```

Du skal kun bruge Docker. Databasen er en fil i projektet, `data/relay.db`, så intet går tabt, hvis Docker bliver ryddet (se [Databasen](#databasen-og-flere-computere)).

![Læringssiden. Til højre viser et omstillingsbord den vej, den seneste besked tog gennem relay.](docs/laeringsside.jpg)

![Grafana-dashboardet med live-data fra demo-klienten i `docker compose`. De to røde felter under "Circuit breakers" er kaos-perioder, hvor den primære udbyder fejler. Trafikken går til backup-udbyderen, og fejlraten forbliver 0 %.](docs/grafana.png)

*Grafana med 8 minutters trafik fra demo-klienten mod de falske udbydere. Den primære udbyder fejler i to perioder (de røde felter under "Circuit breakers"). Breakeren åbner, trafikken går til backup-udbyderen, latency stiger, men fejlraten forbliver 0,00 %.*

Fortsætter du på projektet, så læs [HANDOVER.md](HANDOVER.md): hvor vi er, og hvad de næste trin er.

## Status

| Fase | Indhold | Status |
|---|---|---|
| 1 | Proxy: `/v1/chat/completions` (med og uden streaming), `/v1/models`, tre adaptere, aliaser | ✅ |
| 2 | Pålidelighed: retries, fallback, circuit breaker, fejlsimulator | ✅ |
| 3 | Nøgler, budgetter og rate limits | ✅ (kørt mod både SQLite og Postgres) |
| 4 | Eksakt og semantisk cache, `/v1/embeddings` | ✅ |
| 5 | Smart routing: alias `auto`, LLM- og lokal klassifikator | ✅ målt mod rigtige modeller |
| 6 | Guardrails: maskering af CPR, e-mail, telefon og kort, gendannelse, output-politik | ✅ |
| 7 | Observability og admin-UI: Prometheus, Grafana, OpenTelemetry/Jaeger, `docker compose` | ✅ |
| 8 | Load test og kaos-test | 🟡 overhead og kapacitet målt, kaos-testen under load mangler en gyldig kørsel (se fase 8) |
| – | Læringsside (React) i `docker compose` | ✅ |

## Resultater

Alle tal herunder er målt. Det, der ikke er målt endnu, står som "ikke målt" og er ikke udfyldt med eksempeltal.

| Måling | Resultat | Kilde |
|---|---|---|
| Failover under belastning (8 klienter, 20 s, primær udbyder nede og derefter hængende) | **1.637 forespørgsler, 0 fejl hos klienterne** | [docs/failover-demo.md](docs/failover-demo.md) |
| Breaker åbner efter nedbrud | 0,1 s | samme |
| Budgetstop (team med 4 kr./md.) | advarsel ved 81 %, stop ved 100 %, 127 afvist | [docs/usage-report.md](docs/usage-report.md) |
| Semantisk cache, valgt tærskel 0,97 (dansk testsæt, test-halvdel) | 8 % af omformuleringer fanget, 0 forkerte hits | [docs/semantic-cache-eval.md](docs/semantic-cache-eval.md) |
| Lokal let/svær-klassifikator mod håndmærker (200 forespørgsler, ikke brugt til træning) | 94,5 % enighed, 99 % af de svære fanget | `relay/routing/easy_hard.json` |
| Smart routing: besparelse og kvalitetstab vs. altid stor model | **15 % billigere (10–21 %), 90 % kvalitet (87–93 %)**, klart dårligere svar på 1,5 % af spørgsmålene | [docs/routing-eval.md](docs/routing-eval.md), fase 5 |
| Overhead ved 50 forespørgsler/s | **p50 +3,7 ms, p99 +8,1 ms**. Tid til første token i streams: p50 +4,8 ms, p99 +15,0 ms | [docs/load-test.json](docs/load-test.json), fase 8 |
| Kapacitet, én proces på en bærbar | **100 forespørgsler/s** i alle tre runder. Enkelte runder holdt op til 200 | samme |
| Kaos-fejlrate under load (50/s) | ikke målt gyldigt endnu (se fase 8) | – |
| Guardrails: maskering på danske sætninger (test-halvdel, 99 værdier, 102 sætninger) | **præcision 99,0 %, recall 100 %**; 1 falsk fund (et medlemsnummer) | [docs/guardrails-eval.md](docs/guardrails-eval.md) |
| Guardrails: ekstra tid pr. forespørgsel (1.000 tegn ind og ud, CPU) | p50 2,1 ms, p99 4,4 ms; stream: ~0,07 ms pr. chunk | målt lokalt, se fase 6 |

## Arkitektur

```mermaid
flowchart LR
    C[Klient<br/>OpenAI SDK] -->|/v1/chat/completions| AUTH[Auth<br/>API-nøgle → team]
    AUTH --> GR[Guardrails ind<br/>maskér CPR, e-mail, tlf., kort]
    GR --> RL[Rate limit<br/>token buckets i Redis]
    RL --> BUD[Budget-tjek<br/>kr./måned]
    BUD --> CA{Cache<br/>eksakt + semantisk}
    CA -->|hit| GO[Guardrails ud<br/>output-regler + gendan]
    GO --> C
    CA -.-> RE[(Redis)]
    CA -->|miss| GW[Gateway<br/>alias → targets]
    GW -.-> LOG[(SQLite<br/>kald-log)]
    GW -.->|/metrics| PR[(Prometheus → Grafana)]
    GW -.->|OTLP| JG[(Jaeger<br/>traces)]
    GW --> R[Retry + fallback<br/>circuit breaker pr. udbyder]
    R --> A[Anthropic-adapter<br/>/v1/messages]
    R --> O[OpenAI-kompatibel adapter<br/>/chat/completions]
    R --> L[Ollama-adapter<br/>/api/chat]
    R --> F[Falsk udbyder]
    R --> E[Lokale embeddings<br/>fastembed]
    A --> AU[(Anthropic)]
    O --> OU[(OpenRouter, OpenAI, vLLM …)]
    L --> LU[(Ollama)]
    R -->|svar| GO
```

Alt efter "Guardrails ind" ser kun den maskerede forespørgsel: router, cache, udbyder og kald-log.

Alle adaptere taler OpenAI-formatet ind mod gatewayen. `chat()` returnerer et `chat.completion`, og `stream()` giver `chat.completion.chunk`-objekter. Hver adapter oversætter til og fra sin udbyders API.

### Anthropic-oversættelsen

| OpenAI | Anthropic |
|---|---|
| `system`/`developer`-beskeder | `system` |
| `assistant.tool_calls[].function.arguments` (JSON-streng) | `tool_use`-blok med `input` (objekt) |
| `tool`-beskeder (én pr. resultat) | `tool_result`-blokke samlet i én `user`-besked |
| `tools[].function.parameters` | `tools[].input_schema` |
| `tool_choice`: `auto` / `none` / `required` / navngivet funktion | `auto` / `none` / `any` / `tool` |
| `parallel_tool_calls: false` | `tool_choice.disable_parallel_tool_use` |
| `max_tokens` / `max_completion_tokens` | `max_tokens` (påkrævet, standard fra config) |
| `stop` | `stop_sequences` |
| `image_url` (data-URL eller URL) | `image` med `base64`- eller `url`-kilde |
| stream: `content_block_delta` (`text_delta`, `input_json_delta`) | `delta.content`, `delta.tool_calls[].function.arguments` |
| `stop_reason`: `end_turn` / `max_tokens` / `tool_use` / `refusal` | `finish_reason`: `stop` / `length` / `tool_calls` / `content_filter` |

Ting fra den aktuelle Anthropic-dokumentation (API-version `2026-10-21`), som adapteren tager højde for:

- `temperature`, `top_p` og `top_k` afvises nu på alle modeller, så de fjernes fra forespørgslen.
- Claude Opus 5.5 og Sonnet 5.5 afviser tvunget `tool_choice` (`any`/`tool`). For dem bliver `required` eller en navngivet funktion til `auto` plus en systeminstruks om at kalde værktøjet. Det er "best effort": modellen kan i princippet lade være.
- Adaptiv thinking er slået til som standard. `thinking`-blokke findes ikke i OpenAI-formatet og bliver ikke sendt videre.
- Anthropics egen fallback ved afvisninger (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`) er slået til for Sonnet/Opus 5.5. Den kan slås fra med `options.server_fallback: false` på udbyderen.

- `reasoning_effort` (OpenAI) bliver til `output_config.effort`. `none` slår thinking fra på Haiku. Sonnet og Opus 5.5 tænker altid, så der bliver det til `low`.

### OpenRouter

`relay.yaml` bruger [OpenRouter](https://openrouter.ai) til både hovedmodeller og backup, så der kun skal én nøgle til (`OPENROUTER_API_KEY`):

| Alias | Hovedmodel | Backup | Sidste udvej |
|---|---|---|---|
| `smart` | Claude Sonnet 5.5 | GPT-6.2 Sol | lokal Ollama |
| `fast`, `faq` | Claude Haiku 5.5 | GPT-6 Luna | lokal Ollama |

- OpenRouter er sat op som to udbydere, `openrouter-claude` og `openrouter-gpt`, fordi breakeren sidder på udbyderen. Med én udbyder ville fejl hos Claude også spærre for backuppen.
- Er selve OpenRouter nede, er både hovedmodel og backup væk, og kun Ollama er tilbage.
- OpenRouter kan sende `200 OK` og først bagefter opdage en fejl, som så står inde i svaret. Adapteren læser den og behandler den som enhver anden fejl, så retry og fallback virker.
- `options.extra_body` lægger faste felter på hvert kald. Her er det `provider: {data_collection: deny}`, så OpenRouter kun vælger værter, der ikke gemmer eller træner på forespørgslerne.
- Nye OpenRouter-konti må kun lave 20 kald i minuttet pr. model (set 2026-12-12). Derover svarer den 429, og relay går til backuppen.

### Ollama-oversættelsen

Ollamas `/api/chat` har tool-argumenter som objekter og ingen id på tool calls. Gatewayen laver `call_…`-id'er og slår værktøjsnavnet op igen, når et `tool`-svar kommer tilbage (`tool_name`). Billeder skal være base64-data-URL'er. `max_tokens` bliver til `options.num_predict`.

## Pålidelighed (fase 2)

Et alias er en fallback-kæde. `smart` er f.eks. Claude Sonnet 5.5 → GPT-6.2 Sol → lokal Ollama. For hvert mål i kæden:

| Fejl | Prøv igen på samme udbyder? | Fallback til næste? | Tæller i circuit breaker? |
|---|---|---|---|
| Timeout, connection refused/reset | ja | ja | ja |
| HTTP 408, 409, 425, 429, 5xx, 529 (overloaded) | ja (`Retry-After` respekteres) | ja | ja |
| HTTP 401, 402 (ingen kredit), 403, 404 fra udbyderen, manglende nøgle | nej | ja | ja |
| HTTP 400, 413, 422 (forespørgslen er forkert) | nej | nej, fejlen går til klienten | nej |
| Stream, der fejler eller går i stå før første indhold | ja | ja | ja |
| Stream, der fejler efter indhold er sendt | – | nej, fejlen sendes i streamen | ja |

- **Backoff:** eksponentiel med "full jitter": pausen før retry nummer *n* er tilfældig i `[0, min(max_delay, base·2ⁿ⁻¹)]`.
- **Circuit breaker pr. udbyder:** den åbner efter `breaker_failure_threshold` fejl i træk. Imens springes udbyderen over uden at blive kaldt. Efter `breaker_reset_s` er den halvåben, og præcis én prøve-forespørgsel slipper igennem. Lykkes den, lukker breakeren. Fejler den, åbner den igen.
- **Streams:** gatewayen venter med at vælge udbyder, til den første chunk med indhold er kommet (maks. `first_chunk_timeout_s`). Derfor kan en udbyder, der fejler eller hænger, før den har sendt noget, udskiftes, uden at klienten opdager det. En fejl midt i et svar kan ikke skjules uden at blande to modellers tekst. Den sendes som en `error`-event, og `[DONE]` udelades, så klienten ikke tror, svaret var komplet.
- Svaret har headeren `x-relay-attempts`, så du kan se, hvor mange forsøg der skulle til.

**Fejlsimulator:** den falske udbyder kan sættes til `error` (valgfri status), `timeout`, `connection`, `cut_stream` (efter *n* chunks), `stall` og `latency_ms`, med en `failure_rate`. Det kan gøres i `relay.yaml` eller mens den kører:

```bash
curl -X POST localhost:8000/admin/providers/fake/fake -d '{"fail_mode": "connection"}'
curl localhost:8000/admin/health      # status for circuit breakers
```

`tests/test_reliability.py` viser fallback ved hver fejltype, både med og uden streaming.

**Demo** (`uv run python scripts/demo_failover.py`): 8 klienter med den officielle OpenAI-klient i 20 s, halvdelen med streaming. Primary tages ned (connection refused) efter 5 s, hænger (timeouts) fra 10 s og er rask igen efter 15 s:

| Periode | Primary er | Forespørgsler | Fejl hos klienterne | Betjent af primary / secondary |
|---|---|---:|---:|---|
| 0–5 s | rask | 353 | 0 | 353 / 0 |
| 5–10 s | nede | 407 | 0 | 4 / 403 |
| 10–15 s | hænger | 391 | 0 | 0 / 391 |
| 15–20 s | rask igen | 486 | 0 | 387 / 99 |
| **I alt** | | **1637** | **0 (100 % succes)** | |

Breakeren åbnede 0,1 s efter nedbruddet. Halvåbne prøver hvert 2. sekund fandt udbyderen rask igen 1,3 s efter, den kom tilbage. Imens hang ingen klient på den døde udbyder, kun den ene prøve-forespørgsel. Den fulde tabel pr. sekund står i [docs/failover-demo.md](docs/failover-demo.md).

## Nøgler, budgetter og rate limits (fase 3)

- **API-nøgler** (`rk-…`) tilhører et team og en bruger. Databasen gemmer kun en HMAC-SHA256 af nøglen (med en valgfri `RELAY_KEY_PEPPER`) og de første 10 tegn til visning. Nøglen vises kun én gang, når den oprettes. Nøglerne er tilfældige 256-bit-værdier, så en langsom password-hash ville kun gøre hver forespørgsel langsommere uden at give mere sikkerhed.
- **Rate limits:** to token buckets pr. nøgle i Redis, én for forespørgsler og én for tokens pr. minut. De tjekkes og trækkes i ét Lua-script, så flere gateway-instanser ikke kan race. Prompten estimeres (tegn/4) og trækkes på forhånd. Det faktiske forbrug afregnes bagefter og kan sende bucket'en i minus, så næste kald venter. Ved 429 fortæller `Retry-After` præcis, hvornår der er plads igen.
- **Budgetter** pr. team i kroner pr. måned. Forbruget tælles i Redis og genopbygges fra kald-loggen i databasen, hvis tælleren mangler. Fra 80 % får svarene headeren `x-relay-budget-warning`, og første gang logges en advarsel. Ved 100 % afvises kald med **HTTP 402** `insufficient_quota`. Det er ikke 429, fordi OpenAI-klienten selv prøver 429 igen.
- **Pris** pr. kald beregnes ud fra pristabellen i `relay.yaml` (USD pr. million tokens, omregnet med `usd_to_dkk`).
- **Kald-log:** model, udbyder, tokens, pris, latency, cache-hit, antal forsøg og status for hvert kald, også afviste. Prompts og svar logges ikke. Loggen skrives af én baggrundsskriver i batches, så den ikke forsinker forespørgslerne.
- **Hvis Redis er nede,** lader rate limiteren kald gå igennem (fail open), og budget-tjekket læser databasen direkte. Redis-klienten har korte timeouts og ingen egne retries.

Admin-API'et kræver `RELAY_ADMIN_KEY`:

```bash
H="authorization: Bearer $RELAY_ADMIN_KEY"
curl -H "$H" -X POST localhost:8000/admin/teams -d '{"name": "analyse", "monthly_budget_dkk": 500}'
curl -H "$H" -X POST localhost:8000/admin/teams/1/keys -d '{"user": "ana", "rpm": 120}'
curl -H "$H" "localhost:8000/admin/usage?month=2026-12&format=markdown"
curl -H "$H" "localhost:8000/admin/calls?limit=20"
```

**Rapport** (`uv run python scripts/demo_usage.py`): tre teams sender trafik gennem gatewayen. Falske udbydere står i for Sonnet 5.5 og Haiku 5.5 og prissættes efter deres listepriser:

| Team | Kald | OK | Afvist | Pris (kr.) | Budget (kr.) | Brugt |
|---|---:|---:|---:|---:|---:|---:|
| analyse | 600 | 600 | 0 | 18,66 | 25,00 | 75 % |
| kundeservice | 500 | 373 | 127 | 4,00 | 4,00 | 100 % |
| web | 550 | 550 | 0 | 3,41 | 10,00 | 34 % |

`kundeservice` fik advarslen ved 81 % og blev stoppet ved 100 %. Hele rapporten med opdeling pr. model står i [docs/usage-report.md](docs/usage-report.md). Testene i `tests/test_tenancy.py` dækker nøgler, RPM, TPM, nøgler hver for sig, 80/100 % budget, genopbygning af budget fra Postgres, at Redis kan være nede, kald-loggen og rapporten.

## Caching (fase 4)

Cachen ligger efter budget-tjekket. Et cache-hit tæller derfor stadig i rate limit, men koster 0 kr. og logges med `cache_hit = true`. Svaret har headeren `x-relay-cache: miss | exact | semantic`. Ved semantiske hits kommer `x-relay-cache-score` med.

**Eksakt cache** (alle aliaser): SHA-256 af den normaliserede forespørgsel. Normaliseringen beholder alt, der kan ændre svaret: model, beskeder, værktøjer, temperatur, længde, format og seed. Felter som `stream`, `stream_options`, `user` og `metadata` falder væk. Whitespace bliver samlet til ét mellemrum, så `"Hej  verden "` og `"Hej verden"` rammer det samme. Store og små bogstaver bevares. En stream og en almindelig forespørgsel deler cache: en stream bliver samlet til et svar og gemt, og et cachet svar kan afspilles som stream.

**Semantisk cache** (kun aliaser med `semantic_cache: true`, i `relay.yaml` kun `faq`): embedding af brugerens spørgsmål med en lokal model (`paraphrase-multilingual-MiniLM-L12-v2`, 0,2 GB, CPU). Ingen tekst forlader maskinen. Den bruges kun til forespørgsler med én brugerbesked og uden værktøjer. I en samtale afhænger svaret af de tidligere beskeder, og dem ser cachen ikke. Navnerummet er team + alias + system-prompt + svarindstillinger, så kun selve spørgsmålet sammenlignes.

Fælles regler: cachen er pr. team. Kun svar med `finish_reason` `stop` eller `tool_calls` gemmes, så fejl og afkortede svar ikke caches. `Cache-Control: no-cache` springer opslaget over, og `no-store` hverken læser eller skriver. Er Redis nede, kører gatewayen videre uden cache.

### Tærskel for den semantiske cache

Testsæt: 50 danske spørgsmål i cachen. Til hvert af dem hører 2 omformuleringer, der skal få det cachede svar, og 1 svær negativ, der ligner, men kræver et andet svar ("hårdkogt" i stedet for "blødkogt", "Sverige" i stedet for "Norge", "første" i stedet for "sidste" tog). Dertil kommer 30 urelaterede spørgsmål. Tærsklen er valgt på halvdelen af grupperne, som den laveste uden forkerte hits. Tabellen herunder er målt på den anden halvdel (90 opslag), som ikke indgik i valget:

| tærskel | hit rate | fanget af parafraser | forkerte hits (andel af hits) |
|---:|---:|---:|---:|
| 0.70 | 57 % | 80 % | 11 af 51 (22 %) |
| 0.80 | 39 % | 58 % | 6 af 35 (17 %) |
| 0.85 | 34 % | 52 % | 5 af 31 (16 %) |
| 0.90 | 19 % | 30 % | 2 af 17 (12 %) |
| 0.92 | 18 % | 30 % | 1 af 16 (6 %) |
| 0.94 | 10 % | 18 % | 0 af 9 (0 %) |
| 0.95 | 7 % | 12 % | 0 af 6 (0 %) |
| **0.97 (valgt)** | **4 %** | **8 %** | **0 af 4 (0 %)** |

Alle forkerte hits kom fra de svære negativer. Ingen af de urelaterede spørgsmål kom over 0,59. Konklusionen er ubehagelig, men klar: **med den lille model overlapper "samme spørgsmål sagt anderledes" og "næsten samme spørgsmål" for meget.** "Hvordan koger man et hårdkogt æg?" scorer 0,966 mod "… blødkogt æg?", mens medianen for ægte omformuleringer er 0,84. En sikker tærskel fanger derfor kun de omformuleringer, der næsten er ord for ord. Det er stadig nyttigt til FAQ-trafik, hvor mange stiller det samme spørgsmål med små variationer, og et hit tager 20 ms i stedet for et kald upstream. Men det er ikke en stor besparelse. Derfor er semantisk cache slået fra som standard og kun slået til på `faq`. Hele tabellen med dev-tal, score-fordeling og de tætteste fejl står i [docs/semantic-cache-eval.md](docs/semantic-cache-eval.md). Kør selv: `uv run python evals/semantic_cache/run.py`.

### Embeddings

`POST /v1/embeddings` går gennem samme kæde som chat (auth, rate limit, budget, retry/fallback, kald-log). Udbydere uden embeddings, som Anthropic, springes over i et alias. Aliaset `embed` bruger den lokale model gratis. OpenAI-kompatible udbydere og Ollama (`/api/embed`) kan også bruges. Den officielle klient beder om base64 som standard, og både `float` og `base64` virker.

## Smart routing (fase 5)

`model: "auto"` klassificerer forespørgslen som let eller svær. Lette forespørgsler går til `fast` (Haiku 5.5), svære til `smart` (Sonnet 5.5). Svaret har headeren `x-relay-route`, f.eks. `easy:local`. Der er to klassifikatorer (`smart_routing.classifier` i `relay.yaml`):

- **`llm`:** Haiku svarer EASY eller HARD. Kaldet koster lidt og bliver pristalt, trukket fra teamets budget og logget som `auto:classifier`.
- **`local`** (standard): logistisk regression på den lokale sætnings-embedding plus nogle få tekst-træk. Den er trænet på 160 håndmærkede danske forespørgsler (`evals/routing/train.tsv`, `uv run python evals/routing/train_classifier.py`), er gratis og tager ~0,1 s på CPU.

Hvis klassifikatoren fejler, går forespørgslen til `on_error` (standard `hard`: hellere betale end give et dårligt svar).

**Evaluering** (`evals/routing/run.py`): 200 blandede danske forespørgsler (120 lette, 80 svære). Begge modeller svarer på alle 200. GPT-6.2 Sol, som er fra et andet firma, dømmer den lille models svar mod den stores, én gang i hver rækkefølge. Strategierne "altid stor", "altid lille", "auto (LLM)", "auto (lokal)" og "håndmærker" sammenlignes på kvalitet, pris og latenstid med bootstrap-konfidensintervaller. Alle kald gik gennem relay til OpenRouter.

| Strategi | Til stor model | Kvalitet mod stor model | Klart dårligere svar | Pris pr. 1.000 | Besparelse |
|---|---:|---:|---:|---:|---:|
| Altid stor (Sonnet 5.5) | 100 % | 100 % | 0 % | 10,23 USD | – |
| Altid lille (Haiku 5.5) | 0 % | 74,5 % (70,5–78,5) | 6,2 % (3,2–9,5) | 0,54 USD | 95 % (94–95) |
| `auto`, lokal klassifikator (standard) | 44 % | 90,1 % (87,2–92,9) | 1,5 % (0,0–3,5) | 8,73 USD | 15 % (10–21) |
| `auto`, LLM-klassifikator | 40 % | 90,4 % (87,6–93,1) | 1,0 % (0,0–2,5) | 8,82 USD | 14 % (10–19) |

Det betyder det:

- **Besparelsen er mindre, end man skulle tro.** 56 % af spørgsmålene går til den billige model, men det er de korte. De svære giver lange svar, og de udgør 85 % af regningen hos den store model. Besparelsen afhænger derfor af, hvor mange lette spørgsmål der er, og hvor lange svarene er.
- **Klassifikatoren er ikke flaskehalsen.** Selv med de perfekte håndmærker er besparelsen 14 %.
- **Den lille model er også lidt dårligere på lette spørgsmål** (84 % i snit). Oftest er svaret brugbart, men mindre præcist. Oversættelse (75 %) og hverdagsråd (60 %) er svagest, men der er kun 10–12 spørgsmål i hver.

Forbehold: spørgsmålene er skrevet til testen og er ikke rigtig trafik. Der er kun én dommer. Den gav samme score i begge rækkefølger i 84 % af parrene og valgte oftere det svar, der stod først (165 mod 122 gange). 100 % er heller ikke et realistisk loft, for to svar fra den samme store model ville nok heller ikke altid blive kaldt lige gode. Det er ikke målt. Alle tal står i [docs/routing-eval.md](docs/routing-eval.md), og svar og domme ligger i `evals/routing/results/`.

## Guardrails (fase 6)

Før noget forlader gatewayen, bliver personoplysninger i alle beskeder (også system-, værktøjs- og tidligere assistent-beskeder) skiftet ud med pladsholdere:

```
Ind:   "Mit CPR er 120385-1234, ring på 23 45 67 89"
Til udbyderen: "Mit CPR er [CPR_1], ring på [TELEFON_1]"
Svar fra modellen: "Jeg har noteret [CPR_1] …"
Til klienten:  "Jeg har noteret 120385-1234 …"   (restore: true)
```

| Type | Hvordan den findes |
|---|---|
| CPR | `DDMMÅÅ-XXXX`, `DDMMÅÅXXXX` eller med mellemrum. Datoen skal være gyldig (dag + 60 for erstatningspersonnumre tæller med) |
| E-mail | almindelig adresse-regex, også med æ/ø/å og `+tag` |
| Telefon | 8 cifre, der starter med 2–9, i de almindelige danske skrivemåder, med eller uden `+45`/`0045`/`(+45)`. Tal som `20241231` (en dato) springes over |
| Kort | 13–19 cifre (med mellemrum eller bindestreger), der består Luhn-tjekket og starter med et kendt kortpræfiks (Visa, Mastercard, Dankort, Amex …). EAN-numre (57…) falder fra |

Står der et ord som "CVR", "ordre", "faktura", "konto", "kundenummer" eller "reg." lige foran et tal, bliver det ikke maskeret. Den samme værdi får den samme pladsholder, uanset hvordan den er skrevet. Koblingen mellem pladsholder og værdi findes kun i hukommelsen under forespørgslen.

**Output-politik** (`guardrails.output_rules` i `relay.yaml`) tjekker modellens egen tekst, før pladsholderne sættes tilbage. Da input er maskeret, kommer et CPR- eller kortnummer i svaret fra modellen selv. Det betragtes som en lækage. Regler har typen `pii` (udvalgte typer) eller `regex` (et mønster) og handlingen:

- `block`: svaret erstattes af `block_message` med `finish_reason: "content_filter"`. I en stream stopper indholdet, og resten af streamen læses for at få forbruget med.
- `mask`: fundet erstattes af en etiket som `[EMAIL]` (uden nummer, så den ikke gendannes).

Svaret har headerne `x-relay-pii-masked` (antal maskerede værdier) og `x-relay-guardrail` (f.eks. `block:pii_leak`). Kald-loggen får den maskerede sidste brugerbesked (`prompt_masked`) og hvilken regel der slog til. Fejltekster maskeres også, før de logges. Uden guardrails logges der ingen prompt.

I streams holder filteret de sidste 48 tegn tilbage, så et CPR-nummer eller en pladsholder, der er delt over to chunks, stadig ses hel. Teksten når derfor klienten lidt senere end uden guardrails.

**Cache:** cachen gemmer det maskerede svar. To forespørgsler, der kun adskiller sig i personoplysninger ("send kvittering til anna@…" og "… til bo@…"), deler derfor cache-indgang, og hver klient får sine egne værdier sat ind. Redis indeholder aldrig de rigtige værdier.

**Måling** (`uv run python evals/guardrails/run.py`): 55 skabeloner med pladsholdere udfyldes 3 gange hver med genererede værdier i forskellige formater. Dertil kommer 41 svære negativer: CVR, ordre-, konto-, EAN-, ISBN- og sagsnumre, datoer, beløb, IP-adresser og klokkeslæt. Skabelonerne er delt i en udviklings- og en testhalvdel. Strengt (præcis start, slut og type):

| Testhalvdel | Værdier | Præcision | Recall |
|---|---:|---:|---:|
| CPR | 18 | 100 % | 100 % |
| E-mail | 33 | 100 % | 100 % |
| Telefon | 30 | 96,8 % | 100 % |
| Kort | 18 | 100 % | 100 % |
| **Alle** | 99 | **99,0 %** | **100 %** |

Det ene falske fund er "medlemsnummer 7812-3456", som har samme form som et telefonnummer. Første kørsel gav 98,0 % præcision og 99,0 % recall. I den kørsel tog telefon-regexen et "(" med fra en parentes omkring nummeret. Den fejl er rettet, så testhalvdelen er ikke længere helt blind (se "Hvad gik galt").

## Observability (fase 7)

**Metrics** på `GET /metrics` (Prometheus-format). Labels er team, model og udbyder, aldrig prompttekst.

| Metric | Indhold |
|---|---|
| `relay_requests_total{team,model,provider,status,cache}` | forespørgsler; `status` er `ok`, `error`, `rate_limited` eller `over_budget` |
| `relay_request_duration_seconds` | histogram, så p50/p95/p99 kan regnes ud (`histogram_quantile`) |
| `relay_tokens_total{type}`, `relay_cost_dkk_total{team}` | tokens og pris i kr. |
| `relay_cache_lookups_total{result}` | `exact`, `semantic` eller `miss` |
| `relay_circuit_breaker_state{provider}` | 0 lukket, 1 halvåben, 2 åben (læses ved scrape) |
| `relay_upstream_attempts_total{provider,outcome}` | hvert kald til en udbyder: `ok`, `error:<type>`, `skipped:circuit_open` |
| `relay_pii_masked_total{kind}`, `relay_guardrail_events_total{action,rule}` | guardrails |

**Traces** (OpenTelemetry) slås til med `OTEL_EXPORTER_OTLP_ENDPOINT`. En forespørgsel giver ét trace: HTTP-spannet, `relay.guardrails.mask`, `relay.admit`, `relay.route`, `relay.cache.lookup`, et `relay.upstream`-span pr. forsøg (med udbyder, model og udfald) og det udgående HTTP-kald under hvert forsøg. Svaret har headeren `x-relay-trace-id`. Spans indeholder ingen prompttekst. Det er der en test for.

**Admin-UI** på `/admin/ui`: opret teams og nøgler, sæt budgetter, spær nøgler, se månedens forbrug pr. team, status for circuit breakers og de seneste kald (med maskeret prompt og guardrail-hændelse). Siden kalder admin-API'et med `RELAY_ADMIN_KEY`, som kun gemmes i browserfanen.

### Læringssiden

Mappen `frontend/` er en React-side (TypeScript, Vite) i sin egen container, `web`. nginx sender siden til browseren og stiller `/v1` og `/learn` videre til gatewayen. Siden har otte kapitler med demoer, og alle demoer kalder den rigtige gateway. Omstillingsbordet tegner kun det, svaret fortæller: statuskoden og `x-relay-*`-headerne. Den nye header `x-relay-path` viser hvert forsøg, f.eks. `learn=error:timeout, learn-backup=ok`. Kodeuddragene bliver klippet ud af de rigtige filer, når siden bygges.

Siden har ikke admin-nøglen. Den bruger nogle få endpoints uden nøgle under `/learn`, som kun findes, når config har en `learn:`-sektion (kun `deploy/relay.demo.yaml`). De kan kun røre sidens egne to teams og to falske udbydere. Et krævet header-felt og et tjek af værtsnavnet forhindrer, at andre hjemmesider i din browser kan kalde dem.

Udvikling uden Docker: `cd frontend && npm ci && RELAY_URL=http://localhost:8000 npm run dev`. Test: `npm test`.

### Databasen og flere computere

Databasen er SQLite: én fil i mappen `data/`. Den ligger uden for Docker, så images, containere og volumes kan slettes uden tab.

| Fil | Bruges af | I Git? |
|---|---|---|
| `data/relay.db` | demoen og læringssiden (kun falske AI'er) | ja |
| `data/privat.db` | `relay.yaml` med rigtige modeller | nej, for repoet er offentligt, og filen indeholder det, folk har skrevet (maskeret, men navne og adresser bliver ikke maskeret) |

Sådan tager du dataene med til en anden computer:

```bash
docker compose stop                                   # så filen ikke ændrer sig imens
git add data/relay.db && git commit -m "Gem database" && git push
```

På den anden computer: `git pull`, før du starter Docker. Git kan ikke flette to udgaver af en database. Er den ændret begge steder, skal du vælge den ene: `git checkout --theirs data/relay.db` eller `--ours`.

Til en server med flere relay-instanser kan `DATABASE_URL` pege på Postgres i stedet.

### Hele stakken med `docker compose`

```bash
docker compose up -d --build                # læringssiden, gatewayen, Redis, Prometheus, Grafana, Jaeger
docker compose --profile demo up -d         # også 10 minutters legetrafik, så graferne har noget at vise
docker compose run --rm --build test        # alle Python-tests
```

Demo-klienten (`scripts/demo_traffic.py`) opretter tre teams og sender en blanding af forespørgsler. Hvert 90. sekund får den den primære falske udbyder til at fejle i 25 sekunder. Compose bruger `deploy/relay.demo.yaml`, som kun har falske udbydere, så demoen koster ingenting. Priserne i den er opdigtede, så pris-panelerne har noget at vise. Med `RELAY_CONFIG=relay.yaml` kører de rigtige udbydere bag den samme stak. Så virker læringssidens demoer ikke.

| Tjeneste | Adresse |
|---|---|
| Læringssiden | http://localhost:8080 |
| Gateway og admin-UI | http://localhost:8000, http://localhost:8000/admin/ui (nøgle: `RELAY_ADMIN_KEY`, standard `local-dev-admin`) |
| Grafana (dashboardet `relay` er forsiden) | http://localhost:3000 |
| Prometheus | http://localhost:9090 |
| Jaeger (traces) | http://localhost:16686 |

Portene er kun bundet til `127.0.0.1`. Er en port optaget, kan den flyttes med `WEB_PORT`, `RELAY_PORT`, `GRAFANA_PORT`, `PROMETHEUS_PORT` eller `JAEGER_PORT`, f.eks. med linjen `GRAFANA_PORT=3300` i `.env`. Dashboardet ligger som kode i `deploy/grafana/dashboards/relay.json` og bliver provisioneret ved opstart.

Det ses i demoen (målt i den kørsel, screenshottet er fra, med to kaos-perioder): 12 kald mod den primære udbyder fejlede, altså 6 pr. periode. 5 af dem åbner breakeren, og 1 er prøvekaldet, når breakeren bliver halvåben. 543 kald sprang den primære over og gik direkte til backup. Demo-klienten fik 6.434 svar med 200 og 493 med 429 og ingen fejl. De 429-svar er alle til teamet `data`, som har en lav rate limit.

## Load test og kaos-test (fase 8)

```bash
uv run python scripts/loadtest.py up         # én gateway-proces, Postgres, Redis og to falske HTTP-udbydere
uv run python scripts/loadtest.py overhead   # gateway mod direkte kald til udbyderen
uv run python scripts/loadtest.py capacity   # hæv raten, til gatewayen ikke kan følge med
uv run python scripts/loadtest.py chaos      # dræb og frys den primære udbyder under load
uv run python scripts/loadtest.py report && uv run python scripts/loadtest.py down
```

k6 sender et fast antal nye forespørgsler pr. sekund, uanset hvor langsomt der svares. Hele pipelinen er slået til: nøgle, rate limit, budget, cache-opslag og guardrails. Tracing er slået fra. Udbyderen er falsk, svarer efter 200 ms og bliver kaldt over rigtig HTTP. Alt kører på samme bærbare (i5-1335U, Docker Desktop), også k6. Load-testen bruger Postgres, som resten af stakken også gjorde, da den blev målt. Med SQLite er kapaciteten ikke målt.

**Overhead** ved 50/s i 60 s:

| | Direkte p50 / p99 | Gennem relay p50 / p99 | Forskel |
|---|---:|---:|---:|
| Hele svaret, uden streaming | 201,0 / 202,6 ms | 204,7 / 210,7 ms | 3,7 / 8,1 ms |
| Første token, med streaming | 200,5 / 201,8 ms | 205,3 / 216,8 ms | 4,8 / 15,0 ms |

**Kapacitet.** En runde holder en rate, hvis mindst 99 % af de planlagte forespørgsler bliver færdige, ingen fejler, og p99 er under 450 ms. Kapaciteten er den højeste rate, som mindst to af tre runder holder, når alle lavere rater også gør det. Det er **100/s**.

![Svartid ved stigende belastning. p50 er tæt på 200 ms op til 175 forespørgsler i sekundet. p99 svinger meget fra 125 og op.](docs/load-capacity.png)

Rundernes resultater er meget forskellige over 100/s (de blege prikker): én runde holdt 200/s, en anden knækkede ved 125/s. Maskinen kørte andre ting samtidig, så 100/s er det forsigtige tal. Udbyderen selv svarede på 202 ms i p99 ved 300/s og var altså ikke flaskehalsen.

**Kaos-testen** mangler en gyldig kørsel. Den kørsel, der blev færdig, gav 123 fejl ud af 4.742 forespørgsler (2,6 %), men svartiden var oppe på 2,7 s allerede *før* udbyderen blev dræbt. Tallet blander derfor nedbruddet med en overbelastet maskine og kan ikke bruges til at sige, hvor god fallback er. Scriptet venter nu på en rolig maskine og kasserer kørsler, hvor p95 før det første nedbrud er over 300 ms. Det kasserer aldrig på grund af det, der sker efter nedbruddet. Indtil da er det bedste tal den mindre test i fase 2: 0 fejl i 1.637 forespørgsler.

## Quickstart

For at bruge rigtige modeller skal du kopiere `.env.example` til `.env` og udfylde:

```bash
OPENROUTER_API_KEY=...        # fra openrouter.ai
RELAY_ADMIN_KEY=...           # find selv på en lang nøgle
RELAY_CONFIG=relay.yaml       # rigtige modeller i stedet for de falske
```

Start med `docker compose up -d --build`, og lav et team og en nøgle på http://localhost:8000/admin/ui.

Peg din eksisterende OpenAI-klient på gatewayen:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="rk-...")  # nøgle fra /admin/teams/{id}/keys
r = client.chat.completions.create(model="smart", messages=[{"role": "user", "content": "Hej!"}])
```

Modelnavne er enten et alias fra `relay.yaml` (`smart`, `fast`, `faq`, `local`, `echo`, `embed`) eller `<udbyder>/<model>`, f.eks. `openrouter-claude/anthropic/claude-haiku-5.5`. Svaret har headerne `x-relay-provider` og `x-relay-model`, så du kan se, hvem der svarede.

`scripts/smoke.py` kører tekst, streaming og tool calls mod en kørende gateway med den officielle klient (`uv run python scripts/smoke.py echo smart`). Modellen `echo` er gratis. De andre kalder rigtige udbydere.

## Tests

```bash
docker compose run --rm --build test
```

Python-kommandoerne i resten af README (`uv run …`) er til målinger og kræver [uv](https://docs.astral.sh/uv/) på computeren.

Testene kalder aldrig rigtige udbydere. Upstream-værter er `*.test`-navne, som `respx` svarer på, eller den falske udbyder. `tests/test_openai_client.py` er accepttesten for fase 1. Den starter gatewayen på en rigtig localhost-port og bruger den officielle `openai`-klient mod alle tre adaptere: tekst, streaming, tool calls og streamede tool calls.

## Hvad gik galt

- **Pakkespejl:** maskinen har `UV_INDEX_URL` sat til et internt spejl, som ikke kunne nås. Projektet er installeret fra offentlig PyPI (`UV_INDEX_URL=https://pypi.org/simple`).
- **Lange stier på Windows:** projektmappen ligger så dybt, at nogle filer i `openai`-pakken kom over Windows' grænse på 260 tegn, og importen fejlede. Løsning: læg det virtuelle miljø et kortere sted med `UV_PROJECT_ENVIRONMENT`.
- **SQLite og samtidige skrivninger:** den første kald-log skrev én transaktion pr. kald i baggrunden. Under belastning gav det "database is locked", og rækker forsvandt. Det betød, at budgettet i databasen var lavere end i Redis. Løsning: én skriver med kø, batch-inserts og retry. Det gjorde samtidig demoen 6× hurtigere.
- **Redis-klienten prøvede igen med backoff som standard,** så et Redis-nedbrud kostede ~5 s pr. forespørgsel. Nu er der korte timeouts og ingen retries i klienten.
- **Docker Desktop startede ikke** på udviklingsmaskinen i de første faser. Fase 3 blev derfor først testet mod SQLite og fakeredis. Fra fase 7 kørte alt mod rigtig Postgres og Redis i `docker compose`.
- **Demoens første sekund** har p50 på ~500 ms. Det er opstart (første forbindelser og import), ikke fallback.
- **Den første semantiske tærskel (0,95) var gættet.** Målingen viste, at den giver forkerte hits på svære negativer ("hårdkogt" vs. "blødkogt" æg: 0,966), så den blev hævet til 0,97. Det kostede de fleste hits.
- **Den lokale klassifikators træningsdata og eval-data er skrevet af samme forfatter** i samme stil. 94,5 % enighed med håndmærkerne er derfor nok optimistisk for rigtig trafik, og håndmærker er ikke det samme som "den lille model svarer godt nok". Det sidste målte den betalte evaluering: på de lette spørgsmål fik den lille model 84 % i snit.
- **Guardrails-testsættet er skrevet af den samme, som skrev detektorerne.** Tallene (99 % / 100 %) siger derfor mest om, at de skrivemåder, jeg kendte, virker. Rigtig tekst har andre former, f.eks. "23 45 6789", CPR uden bindestreg midt i et længere tal eller numre skrevet med ord. Den første kørsel på testhalvdelen fandt en reel fejl: `(+45 …)` fik "(" med i fundet. Fejlen blev rettet efter, at testhalvdelen var set, så det rene tal er det fra første kørsel: 98,0 % præcision og 99,0 % recall.
- **Disken løb fuld under fase 7.** `C:` havde ~35 MB fri, da Docker skulle hente images til compose-stakken. Docker Desktops containerd fik I/O-fejl, og ingen images kunne hentes eller listes. Det forklarer nok også, at Docker Desktop ikke ville starte tidligere. Da der var ryddet op på disken, virkede Docker igen.
- **Port 3000 var optaget** af et andet projekts container. Portene i `docker-compose.yml` kan nu flyttes med miljøvariabler.
- **Ét span pr. stream-chunk:** FastAPI-instrumenteringen lavede et `http send`-span for hver SSE-chunk, så et streamet svar gav hundredvis af spans i Jaeger. De spans er slået fra (`exclude_spans`).
- **Fejlrate-panelet viste "No data"**, når der ingen fejl var, fordi serien slet ikke findes. Det er rettet med `or vector(0)`.
- **`anthropic`-SDK'et bruges ikke:** version 1.x bygger på `httpx2`, som `respx` ikke kan mocke. Opgaven kræver `httpx` og `respx`, så Anthropic-adapteren taler rå HTTP. Det giver også fuld kontrol over oversættelsen af stream-events.

- **Gatewayen brød sammen ved 50 forespørgsler/s i den første load test** (p50 på 3,4 s og 55 fejl). `httpcore` gennemgår alle forbindelser i puljen, hver gang en forespørgsel starter eller slutter. En profil viste 38 % af CPU-tiden dér ved 150/s. Forbindelserne er nu delt på 32 små puljer (`relay/providers/transport.py`), og `sniffio` er installeret, så Python ikke leder forgæves efter den ved hvert kald. httpx' standardgrænse på 100 forbindelser er hævet til 1.000.
- **Rate limiteren slap alt igennem, når Redis-puljen var fuld.** Klienten fejlede straks i stedet for at vente, og limiteren er lavet til at fejle åbent. Nu venter den op til 0,5 s på en ledig forbindelse.
- **Kaos-testens tidspunkter forsvandt første gang.** Docker husker kun de seneste 256 hændelser, og sundhedstjek skubbede dem ud. Scriptet følger nu hændelserne live.
- **Det første prisoverslag for routing-testen var for lavt** (2,28 USD). Det regnede ikke med, at modellerne tænker, før de svarer, og at tænke-tokens koster som output. Lofterne på 1.500 tokens pr. svar og 250 pr. dom talte også tænkningen med, så lange svar og domme risikerede at blive klippet af. Det blev opdaget, før der var brugt penge. Nu kører testen først 10 forespørgsler og regner prisen ud fra dem.
- **LLM-klassifikatoren havde den samme fejl:** den bad om højst 3 tokens, men Haiku 5.5 tænker som standard. Nu slår den tænkningen fra.
- **Routing-testen stoppede ved OpenRouters grænse** på 20 kald i minuttet for nye konti. Den ene fejl afbrød de andre kald, der var i gang, og de var allerede betalt. Testen holder nu selv farten under grænsen, og en fejl stopper ikke resten.
- **Svar blev klippet af ved 4.096 tokens.** Det var relays standard, men tænkningen tæller med. 23 af 400 svar i routing-testen blev kortet af, og 4 var helt tomme. Grænsen er nu 16.384, og de 23 svar er kørt om.
- **En besked i forkert tegnsæt gav fejl 500.** Windows' terminal sendte "å" som noget andet end UTF-8, og relay gik ned på det kald. Nu svarer den 400 med en forklaring. Det blev fundet i den sidste prøve med rigtige modeller.
- **Databasen lå i en Docker-volume og forsvandt, da Docker blev ryddet.** Nu er den en fil i projektet.
- **Læringssiden viste 0,00 kr. for et betalt svar.** Prisen blev slået op i et ekstra kald bagefter, og et hurtigt nyt klik kunne nå at lægge en nyere række øverst.

## Kendte begrænsninger

- Under overbelastning bliver rate limit og budgettæller stadig sprunget over en gang imellem, fordi Redis ikke når at svare. I kapacitetstesten, som også kørte langt over kapaciteten, skete det for rate limit ca. 200 gange ud af ca. 100.000. Det er et bevidst valg (hellere åben end nede), men så er grænsen ikke vandtæt.

- Circuit breakers og fejlsimulatorens tilstand lever i hukommelsen i én proces. Med flere instanser har hver instans sine egne breakers.
- En stream, der fejler efter, at indhold er sendt, kan ikke reddes (se ovenfor).
- Priser pr. token er faste i `relay.yaml`. Haiku 5.5 koster 5 gange så meget ved prompts over 100.000 tokens, og det regner relay ikke med.
- Kald, der allerede kører, når budgettet slipper op, får lov at gøre sig færdige. Et team kan derfor overskride sit budget med prisen for de kald, der er i gang.
- Pris på cachede input-tokens (Anthropics prompt caching) er ikke med i pristabellen. Alle prompt-tokens prissættes som almindeligt input, så prisen er en øvre grænse.
- Semantisk cache med den lille lokale model fanger få omformuleringer (8 % ved den valgte tærskel). En større model (f.eks. `multilingual-e5-large`, 2,2 GB) er ikke målt endnu. Opslaget er brute force over højst 5.000 vektorer pr. navnerum. Ved mere end det skal der et vektorindeks til.
- Med guardrails gemmer cachen kun maskerede svar. Uden guardrails (eller for typer, der ikke er slået til) gemmer den eksakte cache svaret som klartekst i Redis med en TTL.
- Guardrails dækker kun de fire typer. Navne, adresser, kontonumre og helbredsoplysninger maskeres ikke. Det kræver en NER-model, og den er ikke valgt.
- Guardrails er regelbaserede og kender ikke sammenhængen. Et 8-cifret tal uden et forklarende ord foran (f.eks. et medlemsnummer) bliver maskeret som telefonnummer.
- I streams bliver værktøjskald-argumenter ikke gendannet eller tjekket (de gør i svar uden stream). `/v1/embeddings` maskerer ikke input. Det er kun relevant, hvis embeddings sendes til en ekstern udbyder.
- Modellen kan omskrive en pladsholder (f.eks. `[cpr_1]` eller `CPR_1`). Så bliver den ikke gendannet, men værdien lækker heller ikke.
- Tabellerne oprettes ved opstart (`create_all`). Der er ingen migrationer (Alembic) endnu.

- `/metrics` kræver ikke login. Den viser team- og modelnavne og priser, men ingen prompts. Den skal kun kunne nås fra det interne netværk (i compose er porten kun på `127.0.0.1`).
- `docker-compose.yml` har standardværdier til en lokal demo (`RELAY_ADMIN_KEY=local-dev-admin`, anonym Grafana-visning). Sæt rigtige værdier i `.env`, før stakken køres andre steder end lokalt.
- Kun `n=1`. `logprobs`, `audio` og `/v1/responses` understøttes ikke.
- Tvunget værktøjsvalg på Sonnet/Opus 5.5 er "best effort" (se ovenfor).
- Ollama-adapteren understøtter ikke billed-URL'er, kun data-URL'er.
