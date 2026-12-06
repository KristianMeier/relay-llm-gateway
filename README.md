# relay

`relay` er en OpenAI-kompatibel API foran Anthropic, enhver OpenAI-kompatibel udbyder og Ollama. Den gør LLM-kald pålidelige, billigere og sporbare for et team.

> Grafana-screenshot kommer i fase 7.

## Status

| Fase | Indhold | Status |
|---|---|---|
| 1 | Proxy: `/v1/chat/completions` (med og uden streaming), `/v1/models`, tre adaptere, aliaser | ✅ |
| 2 | Pålidelighed: retries, fallback, circuit breaker, fejlsimulator | ✅ |
| 3 | Nøgler, budgetter og rate limits | – |
| 4 | Eksakt og semantisk cache | – |
| 5 | Smart routing | – |
| 6 | Guardrails | – |
| 7 | Observability og admin-UI | – |
| 8 | Load test og kaos-test | – |

## Arkitektur

```mermaid
flowchart LR
    C[Klient<br/>OpenAI SDK] -->|/v1/chat/completions| API[FastAPI]
    API --> GW[Gateway<br/>alias → targets]
    GW --> R[Retry + fallback<br/>circuit breaker pr. udbyder]
    R --> A[Anthropic-adapter<br/>/v1/messages]
    R --> O[OpenAI-kompatibel adapter<br/>/chat/completions]
    R --> L[Ollama-adapter<br/>/api/chat]
    R --> F[Falsk udbyder]
    A --> AU[(Anthropic)]
    O --> OU[(OpenAI, Groq, vLLM …)]
    L --> LU[(Ollama)]
```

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

### Ollama-oversættelsen

Ollamas `/api/chat` har tool-argumenter som objekter og ingen id på tool calls. Gatewayen laver `call_…`-id'er og slår værktøjsnavnet op igen, når et `tool`-svar kommer tilbage (`tool_name`). Billeder skal være base64-data-URL'er. `max_tokens` bliver til `options.num_predict`.

## Pålidelighed (fase 2)

Et alias er en fallback-kæde. `smart` er f.eks. Anthropic → en anden OpenAI-kompatibel udbyder → lokal Ollama. For hvert mål i kæden:

| Fejl | Prøv igen på samme udbyder? | Fallback til næste? | Tæller i circuit breaker? |
|---|---|---|---|
| Timeout, connection refused/reset | ja | ja | ja |
| HTTP 408, 409, 425, 429, 5xx, 529 (overloaded) | ja (`Retry-After` respekteres) | ja | ja |
| HTTP 401, 403, 404 fra udbyderen, manglende nøgle | nej | ja | ja |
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

## Quickstart

```bash
cp .env.example .env          # udfyld ANTHROPIC_API_KEY m.fl.
uv sync
uv run uvicorn relay.app:app --port 8000
```

Peg din eksisterende OpenAI-klient på gatewayen:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="unused-for-now")
r = client.chat.completions.create(model="smart", messages=[{"role": "user", "content": "Hej!"}])
```

Modelnavne er enten et alias fra `relay.yaml` (`smart`, `fast`, `local`, `echo`) eller `<udbyder>/<model>`, f.eks. `anthropic/claude-opus-5-5`. Svaret har headerne `x-relay-provider` og `x-relay-model`, så du kan se, hvem der svarede.

`scripts/smoke.py` kører tekst, streaming og tool calls mod en kørende gateway med den officielle klient (`uv run python scripts/smoke.py echo smart`). Modellen `echo` er gratis. De andre kalder rigtige udbydere.

## Tests

```bash
uv run pytest
```

Testene kalder aldrig rigtige udbydere. Upstream-værter er `*.test`-navne, som `respx` svarer på, eller den falske udbyder. `tests/test_openai_client.py` er accepttesten for fase 1. Den starter gatewayen på en rigtig localhost-port og bruger den officielle `openai`-klient mod alle tre adaptere: tekst, streaming, tool calls og streamede tool calls.

## Hvad gik galt

- **Pakkespejl:** maskinen har `UV_INDEX_URL` sat til et internt spejl, som ikke kunne nås. Projektet er installeret fra offentlig PyPI (`UV_INDEX_URL=https://pypi.org/simple`).
- **Lange stier på Windows:** projektmappen ligger så dybt, at nogle filer i `openai`-pakken kom over Windows' grænse på 260 tegn, og importen fejlede. Løsning: læg det virtuelle miljø et kortere sted med `UV_PROJECT_ENVIRONMENT`.
- **Demoens første sekund** har p50 på ~500 ms. Det er opstart (første forbindelser og import), ikke fallback.
- **`anthropic`-SDK'et bruges ikke:** version 1.x bygger på `httpx2`, som `respx` ikke kan mocke. Opgaven kræver `httpx` og `respx`, så Anthropic-adapteren taler rå HTTP. Det giver også fuld kontrol over oversættelsen af stream-events.

## Kendte begrænsninger

- Circuit breakers og fejlsimulatorens tilstand lever i hukommelsen i én proces. Med flere instanser har hver instans sine egne breakers.
- En stream, der fejler efter, at indhold er sendt, kan ikke reddes (se ovenfor).

- Kun `n=1`. `logprobs`, `audio` og `/v1/responses` understøttes ikke.
- Tvunget værktøjsvalg på Sonnet/Opus 5.5 er "best effort" (se ovenfor).
- Ollama-adapteren understøtter ikke billed-URL'er, kun data-URL'er.
