# Guardrails: præcision og recall for maskering

Genereret af `evals/guardrails/run.py`. Sætningerne står i `evals/guardrails/sentences.txt`; hver skabelon med pladsholdere er udfyldt 3 gange med genererede værdier i forskellige formater. Alle værdier er opdigtede, og kortnumrene er offentlige testnumre.

Strengt: et fund tæller kun, hvis start, slut og type passer præcist. *Maskeret* tæller en værdi som skjult, hvis et fund dækker den, uanset type.

## Testhalvdel (tallene i README)

102 sætninger, heraf 21 uden persondata (svære negative).

| Type | Værdier | Fundet korrekt | Falske fund | Overset | Præcision | Recall | Maskeret |
|---|---:|---:|---:|---:|---:|---:|---:|
| CPR | 18 | 18 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| E-mail | 33 | 33 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Telefon | 30 | 30 | 1 | 0 | 96.8% | 100.0% | 100.0% |
| Kort | 18 | 18 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| **Alle** | 99 | 99 | 1 | 0 | 99.0% | 100.0% | 100.0% |

Fejl:

```
FP phone '7812-3456'                  i: Mit medlemsnummer er 7812-3456.
```

## Udviklingshalvdel

104 sætninger, heraf 20 uden persondata (svære negative).

| Type | Værdier | Fundet korrekt | Falske fund | Overset | Præcision | Recall | Maskeret |
|---|---:|---:|---:|---:|---:|---:|---:|
| CPR | 39 | 39 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| E-mail | 21 | 21 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Telefon | 33 | 33 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Kort | 12 | 12 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| **Alle** | 105 | 105 | 0 | 0 | 100.0% | 100.0% | 100.0% |

Fejl:

```
ingen
```
