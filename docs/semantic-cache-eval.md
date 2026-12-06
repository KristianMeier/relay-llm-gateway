# Semantisk cache: valg af tærskel

Model: `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (lokal, fastembed). 50 spørgsmål i cachen,
180 opslag: 100 parafraser (skal ramme),
50 svære negativer og 30 urelaterede (skal ikke ramme).
Genereret af `evals/semantic_cache/run.py`.

**Hit rate** = andel af alle opslag, der besvares fra cachen. **Fanget af
parafraser** = andel af parafraserne, der får deres eget svar. **Forkerte
hits** = hits, hvor brugeren får svaret på et andet spørgsmål.

Tærsklen vælges på dev-halvdelen (laveste tærskel uden forkerte hits) og
måles på test-halvdelen, som ikke indgik i valget. **Valgt: 0.97.**

## Test-halvdel (90 opslag)

| tærskel | hit rate | fanget af parafraser | forkerte hits | heraf svære negativer / urelaterede |
|---:|---:|---:|---:|---:|
| 0.70 | 57 % | 80 % | 11 af 51 (22 %, 95 %-CI 12 %–35 %) | 11 / 0 |
| 0.75 | 50 % | 74 % | 8 af 45 (18 %, 95 %-CI 9 %–31 %) | 8 / 0 |
| 0.80 | 39 % | 58 % | 6 af 35 (17 %, 95 %-CI 8 %–33 %) | 6 / 0 |
| 0.85 | 34 % | 52 % | 5 af 31 (16 %, 95 %-CI 7 %–33 %) | 5 / 0 |
| 0.88 | 26 % | 40 % | 3 af 23 (13 %, 95 %-CI 5 %–32 %) | 3 / 0 |
| 0.90 | 19 % | 30 % | 2 af 17 (12 %, 95 %-CI 3 %–34 %) | 2 / 0 |
| 0.92 | 18 % | 30 % | 1 af 16 (6 %, 95 %-CI 1 %–28 %) | 1 / 0 |
| 0.94 | 10 % | 18 % | 0 af 9 (0 %, 95 %-CI 0 %–30 %) | 0 / 0 |
| 0.95 | 7 % | 12 % | 0 af 6 (0 %, 95 %-CI 0 %–39 %) | 0 / 0 |
| 0.96 | 6 % | 10 % | 0 af 5 (0 %, 95 %-CI 0 %–43 %) | 0 / 0 |
| 0.97 **←** | 4 % | 8 % | 0 af 4 (0 %, 95 %-CI 0 %–49 %) | 0 / 0 |
| 0.98 | 3 % | 6 % | 0 af 3 (0 %, 95 %-CI 0 %–56 %) | 0 / 0 |

## Dev-halvdel (90 opslag, brugt til valget)

| tærskel | hit rate | fanget af parafraser | forkerte hits | heraf svære negativer / urelaterede |
|---:|---:|---:|---:|---:|
| 0.70 | 54 % | 80 % | 9 af 49 (18 %, 95 %-CI 10 %–31 %) | 9 / 0 |
| 0.75 | 50 % | 78 % | 6 af 45 (13 %, 95 %-CI 6 %–26 %) | 6 / 0 |
| 0.80 | 38 % | 60 % | 4 af 34 (12 %, 95 %-CI 5 %–27 %) | 4 / 0 |
| 0.85 | 28 % | 44 % | 3 af 25 (12 %, 95 %-CI 4 %–30 %) | 3 / 0 |
| 0.88 | 24 % | 38 % | 3 af 22 (14 %, 95 %-CI 5 %–33 %) | 3 / 0 |
| 0.90 | 22 % | 34 % | 3 af 20 (15 %, 95 %-CI 5 %–36 %) | 3 / 0 |
| 0.92 | 14 % | 24 % | 1 af 13 (8 %, 95 %-CI 1 %–33 %) | 1 / 0 |
| 0.94 | 10 % | 16 % | 1 af 9 (11 %, 95 %-CI 2 %–44 %) | 1 / 0 |
| 0.95 | 6 % | 8 % | 1 af 5 (20 %, 95 %-CI 4 %–62 %) | 1 / 0 |
| 0.96 | 4 % | 6 % | 1 af 4 (25 %, 95 %-CI 5 %–70 %) | 1 / 0 |
| 0.97 **←** | 2 % | 4 % | 0 af 2 (0 %, 95 %-CI 0 %–66 %) | 0 / 0 |
| 0.98 | 2 % | 4 % | 0 af 2 (0 %, 95 %-CI 0 %–66 %) | 0 / 0 |

## Hele sættet (180 opslag)

| tærskel | hit rate | fanget af parafraser | forkerte hits | heraf svære negativer / urelaterede |
|---:|---:|---:|---:|---:|
| 0.70 | 56 % | 80 % | 20 af 100 (20 %, 95 %-CI 13 %–29 %) | 20 / 0 |
| 0.75 | 50 % | 76 % | 14 af 90 (16 %, 95 %-CI 9 %–24 %) | 14 / 0 |
| 0.80 | 38 % | 59 % | 10 af 69 (14 %, 95 %-CI 8 %–25 %) | 10 / 0 |
| 0.85 | 31 % | 48 % | 8 af 56 (14 %, 95 %-CI 7 %–26 %) | 8 / 0 |
| 0.88 | 25 % | 39 % | 6 af 45 (13 %, 95 %-CI 6 %–26 %) | 6 / 0 |
| 0.90 | 21 % | 32 % | 5 af 37 (14 %, 95 %-CI 6 %–28 %) | 5 / 0 |
| 0.92 | 16 % | 27 % | 2 af 29 (7 %, 95 %-CI 2 %–22 %) | 2 / 0 |
| 0.94 | 10 % | 17 % | 1 af 18 (6 %, 95 %-CI 1 %–26 %) | 1 / 0 |
| 0.95 | 6 % | 10 % | 1 af 11 (9 %, 95 %-CI 2 %–38 %) | 1 / 0 |
| 0.96 | 5 % | 8 % | 1 af 9 (11 %, 95 %-CI 2 %–44 %) | 1 / 0 |
| 0.97 **←** | 3 % | 6 % | 0 af 6 (0 %, 95 %-CI 0 %–39 %) | 0 / 0 |
| 0.98 | 3 % | 5 % | 0 af 5 (0 %, 95 %-CI 0 %–43 %) | 0 / 0 |

## Score-fordeling (bedste match)

| type | min | median | maks |
|---|---:|---:|---:|
| paraphrase | 0.419 | 0.841 | 0.995 |
| negative | 0.380 | 0.656 | 0.966 |
| unrelated | 0.223 | 0.375 | 0.587 |

## Tætteste forkerte match

| score | opslag | matchede cachet spørgsmål |
|---:|---|---|
| 0.966 | Hvordan koger man et hårdkogt æg? | Hvordan koger man et blødkogt æg? |
| 0.938 | Hvad er 20 procent af 150? | Hvad er 15 procent af 200? |
| 0.914 | Hvad er forskellen på en liste og et dictionary i Python? | Hvad er forskellen på en liste og en tuple i Python? |
| 0.906 | Hvornår afgår det første tog fra Aarhus til København? | Hvornår afgår det sidste tog fra Aarhus til København? |
| 0.904 | Hvor mange indbyggere har København? | Hvor mange indbyggere har Danmark? |

## Parafraser med lavest score

| score | opslag | burde matche |
|---:|---|---|
| 0.419 | Hvordan kan jeg resette min kode? | Hvordan nulstiller jeg min adgangskode? |
| 0.454 | Hvad går databeskyttelsesforordningen ud på? | Hvad er de vigtigste punkter i GDPR? |
| 0.504 | Kan appen vises på engelsk i stedet for dansk? | Hvordan skifter jeg sprog i appen? |
| 0.511 | Hvordan foregår en sygemelding hos jer? | Hvordan melder jeg mig syg? |
| 0.516 | Hvad er formlen for body mass index? | Hvordan regner jeg min BMI ud? |
