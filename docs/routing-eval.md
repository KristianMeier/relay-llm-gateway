# Smart routing: evaluering

200 danske forespørgsler (80 svære og 120 lette efter håndmærke), `evals/routing/eval.tsv`.
Svar fra `anthropic/claude-sonnet-5.5` (stor) og `anthropic/claude-haiku-5.5` (lille), dommer `openai/gpt-6.2-sol`. Alle kald gik gennem gatewayen til OpenRouter.
Generér igen med `uv run python evals/routing/run.py report`.

Kvalitet = gennemsnitlig score for svarene, hvor den store models svar er reference (1 = lige så godt,
0,5 = lidt dårligere, 0 = klart dårligere). "Klart dårligere svar" = andel forespørgsler, hvor brugeren fik
et svar, dommeren kaldte klart dårligere. Dommeren så hvert par to gange, én gang i hver rækkefølge, og
tallene er gennemsnittet. Parenteser er 95 %-konfidensintervaller (bootstrap over
forespørgsler, 5000 gentagelser). Latenstid er hele kaldet uden streaming, inkl. klassifikator.

| strategi | andel til stor model | kvalitet vs. stor model | klart dårligere svar | pris pr. 1.000 forespørgsler | besparelse | latenstid, middel | latenstid p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Altid stor (Sonnet 5.5) | 100% | 100.0% (100.0%–100.0%) | 0.0% (0.0%–0.0%) | 10.23 USD / 67 kr. | 0% (0%–0%) | 9.3 s (7.7–11.0) | 31.8 s |
| Altid lille (Haiku 5.5) | 0% | 74.5% (70.5%–78.5%) | 6.2% (3.2%–9.5%) | 0.54 USD / 4 kr. | 95% (94%–95%) | 6.4 s (5.3–7.5) | 23.7 s |
| auto, LLM-klassifikator | 40% | 90.4% (87.6%–93.1%) | 1.0% (0.0%–2.5%) | 8.82 USD / 57 kr. | 14% (10%–19%) | 9.1 s (7.5–10.8) | 32.4 s |
| auto, lokal klassifikator | 44% | 90.1% (87.2%–92.9%) | 1.5% (0.0%–3.5%) | 8.73 USD / 57 kr. | 15% (10%–21%) | 8.6 s (7.0–10.3) | 31.8 s |
| Håndmærker (loft for en klassifikator) | 40% | 90.4% (87.6%–93.1%) | 1.0% (0.0%–2.5%) | 8.79 USD / 57 kr. | 14% (10%–19%) | 8.5 s (6.9–10.2) | 31.8 s |

Klassifikatorer mod håndmærker: LLM: enighed 100%, svære fanget 100%, lette sendt til stor 0. Lokal: enighed 94%, svære fanget 99%, lette sendt til stor 10.
Klassifikatorens egen tid: LLM median 569 ms, lokal median 106 ms.

## Den lille models kvalitet pr. kategori

| mærke | kategori | n | lille models kvalitet |
|---|---|---:|---:|
| easy | definition | 10 | 75% |
| easy | fakta | 25 | 89% |
| easy | format | 10 | 95% |
| easy | hilsen | 5 | 70% |
| easy | hverdag | 10 | 60% |
| easy | klassifikation | 10 | 85% |
| easy | kode | 10 | 88% |
| easy | omskrivning | 10 | 88% |
| easy | oversættelse | 12 | 75% |
| easy | regning | 13 | 96% |
| easy | resume | 5 | 90% |
| hard | analyse | 12 | 58% |
| hard | forklaring | 10 | 62% |
| hard | jura | 5 | 45% |
| hard | kode | 14 | 57% |
| hard | matematik | 11 | 75% |
| hard | plan | 5 | 45% |
| hard | ræsonnement | 12 | 77% |
| hard | skrivning | 11 | 45% |

Brugt i alt: 3.48 USD. Svar afkortet ved max_tokens (16384): 0.
Domme, der ikke kunne læses (talt som 0,5): 0.

Dommeren gav samme score i begge rækkefølger i 84% af parrene. Den valgte svaret, der stod først, 165 gange,
svaret, der stod sidst, 122 gange, og kaldte dem lige gode 113 gange.
