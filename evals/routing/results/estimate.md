| del | model | input-tokens (talt) | output-tokens (forventet) | output-loft | forventet USD | loft USD |
|---|---|---:|---:|---:|---:|---:|
| Svar, stor model | claude-sonnet-5-5 | 8,875 | 96,000 | 300,000 | 0.98 | 3.02 |
| Svar, lille model | claude-haiku-5-5 | 8,875 | 78,000 | 300,000 | 0.04 | 0.15 |
| LLM-klassifikator | claude-haiku-5-5 | 46,675 | 400 | 600 | 0.00 | 0.00 |
| Dommer (input = basis + to svar) | claude-opus-5-5 | 235,275 | 16,000 | 50,000 | 1.26 | 3.65 |
| **I alt** | | | | | **2.28** | **6.82** |

200 forespørgsler (80 svære, 120 lette). Input-tokens er talt med Anthropics gratis count_tokens-endpoint. Forventet output antager 900/200 tokens (stor model, svær/let) og 750/150 (lille model). Loftet er max_tokens (1500 pr. svar, 250 pr. dom), hvor dommerens input også regnes med to svar af fuld længde. Priser fra relay.yaml.